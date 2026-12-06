import pandas as pd
import streamlit as st

from services.monthly_snapshot_rebuild_service import rebuild_monthly_snapshots
from services.portfolio_service import calculate_portfolio
from services.snapshot_audit_service import get_snapshot_audit_report


def _money(value):
    if value is None:
        return "—"
    return f"R$ {float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def render_auditoria() -> None:
    st.title("Auditoria da carteira")
    st.caption("Concilie os fechamentos mensais, identifique lacunas de dados e compare o último snapshot com a carteira atual.")
    uid = int(st.session_state.user_id)

    with st.expander("Reconstruir snapshots históricos", expanded=False):
        st.write("A reconstrução atualiza os meses disponíveis e pode ser executada novamente sem criar snapshots duplicados.")
        with st.form("audit_rebuild_snapshots_form"):
            confirm = st.checkbox(
                "Confirmo consultar novamente os dados históricos e atualizar os fechamentos",
                key="audit_confirm_snapshot_rebuild",
            )
            submit = st.form_submit_button("Reconstruir histórico", use_container_width=True)
        if submit:
            if not confirm:
                st.error("Confirme a reconstrução antes de continuar.")
            else:
                try:
                    with st.spinner("Consultando preços, proventos e índices históricos. Isso pode levar alguns minutos..."):
                        result = rebuild_monthly_snapshots(uid)
                    st.success(
                        f"Processados {result.get('meses_processados', 0)} mês(es): "
                        f"{result.get('criados', 0)} criado(s), {result.get('atualizados', 0)} atualizado(s) "
                        f"e {result.get('removidos', 0)} removido(s)."
                    )
                    for error in result.get("erros", []):
                        st.warning(error)
                    for skipped in result.get("ignorados", []):
                        st.warning(skipped)
                except Exception as exc:
                    st.error("Não foi possível reconstruir os snapshots históricos.")
                    st.code(str(exc))

    report = get_snapshot_audit_report(uid)
    audit_run = report["auditoria_execucao"]
    if report["sem_aplicacoes"]:
        st.info("Cadastre uma compra ou aplicação de renda fixa para iniciar a auditoria mensal.")
        return

    if audit_run:
        st.subheader("Última reconstrução")
        started = audit_run["iniciado_em"]
        finished = audit_run["concluido_em"]
        a, b, c, d = st.columns(4)
        a.metric("Status", audit_run["status"])
        b.metric("Meses processados", audit_run["meses_processados"])
        c.metric("Criados / atualizados", f"{audit_run['criados']} / {audit_run['atualizados']}")
        d.metric("Finalizada em", finished.strftime("%d/%m/%Y %H:%M") if finished else "—")
        st.caption(f"Execução iniciada em {started:%d/%m/%Y %H:%M}. Os motivos de meses ignorados e erros permanecem registrados para consulta.")
        for error in audit_run["erros"]:
            st.warning(error)
        with st.expander("Histórico das últimas reconstruções"):
            run_history = pd.DataFrame([{
                "Início": row["iniciado_em"],
                "Conclusão": row["concluido_em"],
                "Status": row["status"],
                "Meses": row["meses_processados"],
                "Criados": row["criados"],
                "Atualizados": row["atualizados"],
                "Removidos": row["removidos"],
                "Meses ignorados": len(row["ignorados"]),
                "Erros": len(row["erros"]),
            } for row in report["historico_execucoes"]])
            st.dataframe(run_history, use_container_width=True, hide_index=True)
    else:
        st.info("Ainda não há execução registrada. Reconstrua os snapshots para guardar o resultado e os motivos de eventuais lacunas.")

    latest = report["ultimo_snapshot"]
    metric_cols = st.columns(4)
    metric_cols[0].metric("Meses esperados", report["meses_esperados"])
    metric_cols[1].metric("Meses com snapshot", report["meses_com_snapshot"])
    metric_cols[2].metric("Fechamentos com divergência", len(report["divergencias"]))
    metric_cols[3].metric("Último fechamento", latest.data_snapshot.strftime("%m/%Y") if latest else "—")

    if latest:
        try:
            current = calculate_portfolio(uid)
            current_value = current.get("patrimonio_brl")
            closing_value = latest.patrimonio_brl
            delta = float(current_value - closing_value) if current_value is not None and closing_value is not None else None
            st.metric(
                "Carteira atual versus último fechamento",
                _money(current_value),
                delta=_money(delta) if delta is not None else None,
                help=f"Último snapshot: {latest.data_snapshot:%d/%m/%Y}. A diferença inclui a variação de mercado e os movimentos posteriores ao fechamento.",
            )
            for error in current.get("quote_errors", []):
                st.caption(error)
        except Exception as exc:
            st.warning(f"Não foi possível comparar a carteira atual com o último fechamento: {exc}")

    st.subheader("Conciliação mensal")
    monthly = pd.DataFrame(report["meses"])
    if monthly.empty:
        st.info("Não há fechamentos mensais para apresentar.")
        return

    st.download_button(
        "Baixar conciliação em CSV",
        data=monthly.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
        file_name="conciliacao_snapshots.csv",
        mime="text/csv",
        key="download_snapshot_audit_csv",
    )
    st.dataframe(
        monthly.style.format({
            "Patrimônio (R$)": "R$ {:,.2f}",
            "Custo (R$)": "R$ {:,.2f}",
            "Resultado (R$)": "R$ {:,.2f}",
            "Realizado (R$)": "R$ {:,.2f}",
            "Não realizado (R$)": "R$ {:,.2f}",
            "Rentabilidade (%)": "{:,.2f}%",
            "Compras desde fechamento anterior (R$)": "R$ {:,.2f}",
            "Vendas desde fechamento anterior (R$)": "R$ {:,.2f}",
            "Proventos a receber (R$)": "R$ {:,.2f}",
            "Diferença patrimônio vs itens (R$)": "R$ {:,.2f}",
            "Diferença custo vs itens (R$)": "R$ {:,.2f}",
        }, na_rep="—"),
        use_container_width=True,
        hide_index=True,
    )

    if report["divergencias"]:
        st.subheader("Pontos para revisar")
        st.dataframe(pd.DataFrame(report["divergencias"]), use_container_width=True, hide_index=True)
    missing = monthly[monthly["Status"].isin(["Sem snapshot", "Ignorado"])]
    if not missing.empty:
        st.subheader("Lacunas e meses ignorados")
        st.dataframe(missing[["Data", "Status", "Motivo"]], use_container_width=True, hide_index=True)

    allocation = report["alocacao_ultimo_snapshot"]
    if allocation:
        st.subheader("Composição no último fechamento")
        st.dataframe(
            pd.DataFrame(allocation).style.format({
                "Patrimônio (R$)": "R$ {:,.2f}",
                "Custo (R$)": "R$ {:,.2f}",
            }),
            use_container_width=True,
            hide_index=True,
        )
