import pandas as pd
import streamlit as st

from services.cash_service import cash_balances, list_cash_movements


def _fmt(value, currency="BRL"):
    if value is None:
        return "—"
    symbol = "US$" if currency == "USD" else "R$"
    return f"{symbol} {float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def render_caixa() -> None:
    st.title("Caixa")
    st.caption("Saldos e movimentações são gerados automaticamente por compras, aplicações, juros, amortizações, resgates, impostos e proventos.")
    uid = int(st.session_state.user_id)
    balances = cash_balances(uid)
    left, right = st.columns(2)
    left.metric("Saldo em BRL", _fmt(balances["BRL"]))
    right.metric("Saldo em USD", _fmt(balances["USD"], "USD"))

    st.subheader("Movimentações automáticas")
    movements = list_cash_movements(uid)
    if not movements:
        st.info("As movimentações aparecerão aqui quando forem registradas operações, recebimentos ou pagamentos de impostos.")
        return

    rows = [{
        "Data": item.data_movimentacao,
        "Tipo": item.tipo,
        "Moeda": item.moeda,
        "Valor": _fmt(item.valor, item.moeda),
        "Equivalente em BRL": _fmt(item.valor_brl),
        "Descrição": item.descricao,
    } for item in movements]
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    st.caption("Se o caixa disponível na moeda da compra for insuficiente, o sistema registra automaticamente o aporte externo necessário.")
