import pandas as pd
import streamlit as st

from services.cash_service import list_cash_movements, rebuild_user_cash_ledger


def _fmt(value, currency="BRL"):
    if value is None:
        return "—"
    symbol = "US$" if currency == "USD" else "R$"
    return f"{symbol} {float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def render_caixa() -> None:
    st.title("Fluxos de aporte e retirada")
    st.caption(
        "Esta tela mantém o extrato para auditoria. Cada compra ou aplicação é pareada "
        "com um aporte; cada venda, provento ou recebimento é pareado com uma retirada. "
        "Por essa convenção, o saldo de caixa é sempre zero e não representa dinheiro disponível."
    )
    uid = int(st.session_state.user_id)

    if st.button("Reprocessar fluxos", key="rebuild_user_cash_flows"):
        rebuild_user_cash_ledger(uid)
        st.success("Fluxos reconstruídos. O saldo modelado de caixa é zero.")

    st.subheader("Extrato de fluxos")
    movements = list_cash_movements(uid)
    if not movements:
        st.info("Os fluxos aparecerão aqui quando houver compras, vendas, aplicações ou recebimentos.")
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
    st.caption("O extrato registra os fluxos pareados, mas não acompanha saldo disponível nem dinheiro parado em caixa.")
