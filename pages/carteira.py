from decimal import Decimal

import pandas as pd
import streamlit as st

from services.portfolio_service import calculate_portfolio
from services.performance_service import calculate_performance
from services.quote_service import clear_quote_cache
from services.snapshot_service import list_snapshots
from services.monthly_snapshot_rebuild_service import rebuild_monthly_snapshots
from services.brapi_fixed_income import clear_fixed_income_api_cache


def _num(value: Decimal | None, decimals: int = 2) -> str:
    if value is None:
        return "-"
    return f"{float(value):,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _brl(value: Decimal | None) -> str:
    return "-" if value is None else f"R$ {_num(value, 2)}"


def _original(value: Decimal | None, moeda: str) -> str:
    if value is None:
        return "-"
    symbol = "US$" if moeda == "USD" else "R$"
    return f"{symbol} {_num(value, 4)}"


def _pct(value: Decimal | None) -> str:
    return "-" if value is None else f"{_num(value, 2)}%"


def _format_position_table(positions: list[dict]) -> pd.DataFrame:
    rows = []
    for pos in positions:
        rows.append({
            "Ativo": pos["codigo"],
            "Tipo": pos["tipo_label"],
            "Qtd.": float(pos["quantidade"]),
            "Preço médio": _original(pos["custo_medio_unitario_original"], pos["moeda"]),
            "Cotação atual": _original(pos["cotacao_atual_original"], pos["moeda"]),
            "Valor de mercado": _brl(pos["valor_mercado_brl"]),
            "Resultado": _brl(pos["resultado_nao_realizado_brl"]),
            "Rentabilidade": _pct(pos["rentabilidade_pct"]),
            "% carteira": _pct(pos["peso_carteira"]),
        })
    return pd.DataFrame(rows)


def _group_fixed_income_positions(positions: list[dict]) -> list[dict]:
    grouped = {}
    for position in positions:
        if position["produto"] == "Tesouro Direto":
            key = ("Tesouro Direto", position.get("tesouro_symbol") or position["codigo"])
        else:
            key = (
                position["produto"], position["codigo"].strip().casefold(),
                position.get("nome", "").strip().casefold(), position["indexador"],
                str(position.get("taxa_percentual") or ""), position.get("data_vencimento"),
                bool(position.get("isento_ir")),
            )
        grouped.setdefault(key, []).append(position)
    result = []
    for group in grouped.values():
        first = group[0]
        cost = sum((item["custo_posicao_brl"] for item in group), Decimal("0"))
        market = sum((item["valor_mercado_brl"] for item in group), Decimal("0"))
        quantity = sum((item["quantidade"] for item in group), Decimal("0"))
        result.append({
            **first,
            "codigo": first.get("tesouro_titulo") or first["codigo"],
            "quantidade": quantity,
            "custo_posicao_brl": cost,
            "valor_mercado_brl": market,
            "resultado_nao_realizado_brl": market - cost,
            "rentabilidade_pct": (market - cost) / cost * Decimal("100") if cost > 0 else Decimal("0"),
            "aplicacoes_count": len(group),
        })
    return result


def _history_dataframe(snapshots) -> pd.DataFrame:
    rows = []
    for s in snapshots:
        rows.append({
            "Data": s.data_snapshot,
            "Patrimônio": float(s.patrimonio_brl),
            "Custo das posições": float(s.custo_posicoes_brl),
            "Resultado total": float(s.resultado_total_brl),
            "Rentabilidade (%)": float(s.rentabilidade_pct),
            "Resultado não realizado": float(s.resultado_nao_realizado_brl),
            "Resultado realizado": float(s.resultado_realizado_brl),
            "USD/BRL": float(s.usd_brl) if s.usd_brl is not None else None,
        })
    return pd.DataFrame(rows)


def render_history(usuario_id: int) -> None:
    st.subheader("Histórico da carteira")
    st.caption("Os snapshots são reconstruídos no fechamento de cada mês desde a primeira aplicação, com séries históricas de mercado.")

    snapshots = list_snapshots(usuario_id)
    if not snapshots:
        st.info("Ainda não existe histórico mensal. Use **Reconstruir snapshots históricos** para carregar os fechamentos desde a primeira aplicação.")
        return

    history = _history_dataframe(snapshots)
    chart_data = history[["Data", "Patrimônio", "Custo das posições"]].set_index("Data")
    st.line_chart(chart_data, use_container_width=True)

    result_data = history[["Data", "Resultado total"]].set_index("Data")
    st.line_chart(result_data, use_container_width=True)

    st.dataframe(
        history.sort_values("Data", ascending=False)
            .style.format({
                "Patrimônio": "R$ {:,.2f}",
                "Custo das posições": "R$ {:,.2f}",
                "Resultado total": "R$ {:,.2f}",
                "Rentabilidade (%)": "{:,.2f}%",
                "Resultado não realizado": "R$ {:,.2f}",
                "Resultado realizado": "R$ {:,.2f}",
                "USD/BRL": "{:,.4f}",
            }, na_rep="—"),
        use_container_width=True,
        hide_index=True,
    )


def render_performance(usuario_id: int, portfolio: dict) -> None:
    st.subheader("Rentabilidade ajustada aos fluxos")
    try:
        performance = calculate_performance(usuario_id, portfolio)
    except Exception as exc:
        st.error("Não foi possível calcular a rentabilidade ajustada aos fluxos.")
        st.code(str(exc))
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("XIRR / MWR anualizada", _pct(performance["xirr_pct"]))
    c2.metric("TWR acumulada", _pct(performance["twr_pct"]))
    c3.metric("TWR anualizada", _pct(performance["twr_anualizada_pct"]))
    c4.metric("Ganho econômico acumulado", _brl(portfolio["resultado_economico_com_proventos_brl"]))

    st.markdown("#### Rentabilidade acima da inflação")
    r1, r2, r3 = st.columns(3)
    r1.metric("XIRR real anualizada", _pct(performance["xirr_real_pct"]))
    r2.metric("TWR real acumulada", _pct(performance["twr_real_pct"]))
    r3.metric("TWR real anualizada", _pct(performance["twr_real_anualizada_pct"]))
    st.caption(performance["rentabilidade_real_status"])
    if performance["xirr_real_data_fim"]:
        st.caption(f"XIRR real avaliada até o snapshot de {performance['xirr_real_data_fim']:%d/%m/%Y}.")

    st.caption(
        f"Resultado realizado: {_brl(portfolio['resultado_realizado_brl'])} | "
        f"Resultado não realizado: {_brl(portfolio['resultado_nao_realizado_brl'])} | "
        f"Proventos líquidos confirmados: {_brl(portfolio['proventos_liquido_brl'])}"
    )
    if not performance["valuation_disponivel"]:
        st.warning("O XIRR depende de avaliações completas. Confira a conexão com a BRAPI para obter os indicadores macroeconômicos e as cotações do Tesouro Direto.")
    elif performance["xirr_pct"] is None:
        st.info("Ainda não há fluxos com entradas e saídas suficientes para encontrar uma XIRR.")

    if performance["twr_pct"] is None:
        st.info("O TWR aparecerá depois que houver pelo menos dois snapshots válidos da carteira.")
    elif performance["twr_data_inicio"] and performance["twr_data_fim"]:
        st.caption(
            f"TWR calculada entre {performance['twr_data_inicio']:%d/%m/%Y} e "
            f"{performance['twr_data_fim']:%d/%m/%Y}, com "
            f"{performance['twr_snapshots']} snapshots disponíveis."
        )

    if performance["proventos_sem_confirmacao"]:
        st.warning(
            f"{performance['proventos_sem_confirmacao']} provento(s) pago(s) sem imposto/câmbio confirmado "
            "ficaram fora do XIRR e do TWR."
        )

    st.caption(
        "Na XIRR, cada compra é um aporte negativo; vendas e proventos líquidos confirmados são retiradas positivas. "
        "O valor final considera apenas as posições abertas; o caixa parado fica fora do cálculo."
    )
    st.caption(
        "O TWR usa compras como aportes e vendas/proventos como retiradas, excluindo o caixa dos snapshots. "
        "Ele encadeia retornos Modified Dietz entre fechamentos mensais e pode desconsiderar o tempo em que o dinheiro ficou parado."
    )

    if performance["twr_intervalos"]:
        frame = pd.DataFrame([{
            "Início": row["data_inicio"],
            "Fim": row["data_fim"],
            "Fluxos no período": float(row["fluxos_brl"]),
            "TWR do período": float(row["rentabilidade_pct"]),
        } for row in performance["twr_intervalos"]])
        st.dataframe(
            frame.style.format({
                "Fluxos no período": "R$ {:,.2f}",
                "TWR do período": "{:,.2f}%",
            }),
            use_container_width=True,
            hide_index=True,
        )

    if performance["twr_real_intervalos"]:
        st.subheader("Intervalos do TWR real")
        frame = pd.DataFrame([{
            "Início": row["data_inicio"],
            "Fim": row["data_fim"],
            "Fluxos no período": float(row["fluxos_brl"]),
            "TWR real do período": float(row["rentabilidade_pct"]) if row["rentabilidade_pct"] is not None else None,
            "Status": row["status"],
        } for row in performance["twr_real_intervalos"]])
        st.dataframe(
            frame.style.format({
                "Fluxos no período": "R$ {:,.2f}",
                "TWR real do período": "{:,.2f}%",
            }, na_rep="—"),
            use_container_width=True,
            hide_index=True,
        )


def render_carteira() -> None:
    st.title("Carteira")
    st.caption("Patrimônio, valor de mercado e valorização com cotações atuais da BRAPI.")

    uid = int(st.session_state.user_id)
    top_a, top_b, top_c = st.columns([1.2, 2.0, 2.8])
    with top_a:
        if st.button("Atualizar cotações", key="btn_atualizar_cotacoes", use_container_width=True):
            clear_quote_cache()
            clear_fixed_income_api_cache()
            st.rerun()
    with top_b:
        with st.form("rebuild_monthly_snapshots_form"):
            confirm_rebuild = st.checkbox(
                "Confirmo buscar novamente os dados históricos e substituir os fechamentos mensais",
                key="confirm_monthly_snapshot_rebuild",
            )
            rebuild = st.form_submit_button("Reconstruir snapshots históricos", use_container_width=True)
        if rebuild:
            if not confirm_rebuild:
                st.error("Confirme a reconstrução antes de continuar.")
            else:
                try:
                    with st.spinner("Consultando preços, proventos e índices históricos; isso pode levar alguns minutos..."):
                        result = rebuild_monthly_snapshots(uid)
                    st.success(
                        f"Reconstrução processada: {result.get('criados', 0)} snapshot(s) criado(s), "
                        f"{result.get('atualizados', 0)} atualizado(s), {result.get('removidos', 0)} "
                        f"registro(s) diário(s) legado(s) removido(s), em {result.get('meses_processados', 0)} mês(es). "
                        f"Proventos: {result.get('proventos_criados', 0)} novos e "
                        f"{result.get('proventos_atualizados', 0)} atualizados."
                    )
                    for error in result.get("erros", []):
                        st.error(error)
                    for skipped in result.get("ignorados", []):
                        st.warning(f"Mês não reconstruído: {skipped}")
                except Exception as exc:
                    st.error("Não foi possível reconstruir os snapshots históricos.")
                    st.code(str(exc))

    try:
        portfolio = calculate_portfolio(uid)
    except Exception as exc:
        st.error("Não foi possível calcular a carteira.")
        st.code(str(exc))
        return

    positions = portfolio["posicoes"]
    if portfolio["quote_errors"]:
        for err in portfolio["quote_errors"]:
            st.warning(err)
        st.caption("Ativos sem cotação não entram no patrimônio até que a BRAPI disponibilize o preço.")
    for err in portfolio.get("renda_fixa_erros", []):
        st.warning(err)
    projected_ipca = portfolio.get("renda_fixa_ipca_projecao_manual", [])
    if projected_ipca:
        st.info(
            "Projeção mensal manual de IPCA usada nas posições: "
            + ", ".join(projected_ipca)
            + ". Quando a BRAPI publicar o IPCA realizado, ele substituirá a projeção no próximo recálculo."
        )
    pending_bonus_costs = portfolio.get("bonificacao_custo_pendente", [])
    if pending_bonus_costs:
        st.warning(
            "Falta o custo fiscal informado pela administração para bonificações de: "
            + ", ".join(pending_bonus_costs)
            + ". O preço médio exibido ainda não inclui esse custo."
        )

    market = portfolio["patrimonio_brl"]
    total_result = portfolio["resultado_total_brl"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Patrimônio total", _brl(market))
    c2.metric("Custo das posições", _brl(portfolio["total_custo_brl"]))
    c3.metric("Resultado total", _brl(total_result), delta=_brl(total_result))
    c4.metric("Rentabilidade", _pct(portfolio["rentabilidade_total_pct"]), delta=_pct(portfolio["rentabilidade_total_pct"]))
    if portfolio.get("proventos_a_receber_brl"):
        st.caption(
            f"O patrimônio inclui {_brl(portfolio['proventos_a_receber_brl'])} em proventos líquidos a receber "
            f"({portfolio.get('proventos_a_receber_quantidade', 0)} evento(s) após a Data COM e ainda não pagos)."
        )
        st.caption("Reconstrua os snapshots históricos para atualizar os fechamentos antigos e o TWR com esses recebíveis.")
    if portfolio.get("proventos_a_receber_sem_imposto"):
        st.warning(
            f"{portfolio['proventos_a_receber_sem_imposto']} provento(s) a receber sem imposto confirmado "
            "não entraram no patrimônio nem na rentabilidade."
        )
    if portfolio.get("proventos_a_receber_sem_cambio"):
        st.warning(
            f"{portfolio['proventos_a_receber_sem_cambio']} provento(s) a receber sem câmbio disponível "
            "não entraram no patrimônio nem na rentabilidade."
        )

    c5, c6, c7 = st.columns(3)
    c5.metric("Resultado realizado", _brl(portfolio["resultado_realizado_brl"]))
    c6.metric("Resultado não realizado", _brl(portfolio["resultado_nao_realizado_brl"]))
    c7.metric("USD/BRL", _num(portfolio["usd_brl"], 4) if portfolio["usd_brl"] else "-")

    st.divider()
    tab_pos, tab_hist, tab_perf = st.tabs(["Posições", "Histórico", "Rentabilidade"])

    with tab_hist:
        render_history(uid)

    with tab_perf:
        render_performance(uid, portfolio)

    with tab_pos:
        rf_positions = portfolio.get("renda_fixa_posicoes", [])
        if not positions and not rf_positions:
            st.info("Sua carteira ainda não possui posições abertas. Cadastre compras em Aportes ou aplicações em Renda fixa para começar.")
            return

        if positions:
            f1, f2 = st.columns([1.5, 2.5])
            tipos = ["Todos"] + sorted({p["tipo_label"] for p in positions})
            filtro_tipo = f1.selectbox("Filtrar por tipo", tipos, key="carteira_filtro_tipo")
            filtro_codigo = f2.selectbox("Filtrar por ativo", ["Todos"] + [p["codigo"] for p in positions], key="carteira_filtro_ativo")

            filtered = positions
            if filtro_tipo != "Todos":
                filtered = [p for p in filtered if p["tipo_label"] == filtro_tipo]
            if filtro_codigo != "Todos":
                filtered = [p for p in filtered if p["codigo"] == filtro_codigo]

            st.dataframe(_format_position_table(filtered), use_container_width=True, hide_index=True)
            st.caption(f"{len(filtered)} posição(ões) de renda variável aberta(s). Cotações são atualizadas pela BRAPI.")

            st.divider()
            st.subheader("Detalhamento da renda variável")
            selected_code = st.selectbox("Selecione um ativo", [p["codigo"] for p in filtered], key="carteira_ativo_detalhe")
            selected = next(p for p in filtered if p["codigo"] == selected_code)

            d1, d2, d3, d4, d5 = st.columns(5)
            d1.metric("Quantidade", _num(selected["quantidade"], 8))
            d2.metric("Preço médio", _original(selected["custo_medio_unitario_original"], selected["moeda"]))
            d3.metric("Cotação atual", _original(selected["cotacao_atual_original"], selected["moeda"]))
            d4.metric("Valor de mercado", _brl(selected["valor_mercado_brl"]))
            d5.metric("Resultado", _brl(selected["resultado_nao_realizado_brl"]), delta=_pct(selected["rentabilidade_pct"]))

            if selected["nome"]:
                st.caption(f"{selected['codigo']} — {selected['nome']}")
            if selected["variacao_dia_pct"] is not None:
                st.caption(f"Variação no dia: {_pct(selected['variacao_dia_pct'])}")
            if selected["atualizado_em"]:
                st.caption(f"Cotação informada pela BRAPI em {selected['atualizado_em'].strftime('%d/%m/%Y %H:%M:%S')}")

            if selected["tipo"] in {"STOCK", "ETF"}:
                st.info("Stocks e ETFs internacionais são exibidos em BRL usando a cotação em USD e o USD/BRL atual da BRAPI. O custo histórico usa o câmbio registrado na operação.")

        if rf_positions:
            st.divider()
            st.subheader("Posições de renda fixa")
            grouped_rf_positions = _group_fixed_income_positions(rf_positions)
            st.dataframe(pd.DataFrame([{
                "Investimento": p["codigo"],
                "Aplicações": p["aplicacoes_count"],
                "Produto": p["produto"],
                "Indexador": p["indexador"],
                "Aplicado líquido": float(p["custo_posicao_brl"]),
                "Saldo líquido atual": float(p["valor_mercado_brl"]),
                "Resultado": float(p["resultado_nao_realizado_brl"]),
                "Rentabilidade": float(p["rentabilidade_pct"]),
                "Vencimento": p["data_vencimento"] or "—",
            } for p in grouped_rf_positions]).style.format({
                "Aplicado líquido": "R$ {:,.2f}",
                "Saldo líquido atual": "R$ {:,.2f}",
                "Resultado": "R$ {:,.2f}",
                "Rentabilidade": "{:,.2f}%",
            }), use_container_width=True, hide_index=True)
            st.caption("Aplicações no mesmo título são agrupadas nesta tabela; o cálculo de cada aplicação continua usando sua própria data e seus próprios fluxos.")
