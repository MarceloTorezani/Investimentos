from datetime import date
from io import BytesIO

import pandas as pd
import streamlit as st

from services.report_service import build_investment_report

ASSET_FILTERS = [
    "Todas", "Ação nacional", "FII", "BDR", "Stock", "ETF internacional", "Renda fixa",
]


def _sum_column(rows, key):
    return sum(float(row.get(key) or 0) for row in rows)


def _brl(value):
    return f"R$ {float(value or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _workbook_bytes(report: dict) -> bytes:
    buffer = BytesIO()
    sheets = [
        ("Evolucao mensal", report["snapshots"]),
        ("Rentabilidade real", report["rentabilidade_real_mensal"]),
        ("Posicoes corrigidas", report["posicoes_corrigidas"]),
        ("Operacoes", report["operacoes"]),
        ("Proventos", report["proventos"]),
        ("Renda fixa", report["renda_fixa"]),
        ("Resumo anual", report["resumo_anual"]),
        ("Pendencias", report["pendencias"]),
    ]
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, rows in sheets:
            pd.DataFrame(rows).to_excel(writer, sheet_name=name, index=False)
    return buffer.getvalue()


def render_relatorios() -> None:
    st.title("Relatórios da carteira")
    st.caption("Consolide operações, proventos, renda fixa e evolução patrimonial em um período escolhido.")

    today = date.today()
    c1, c2, c3 = st.columns([1, 1, 1.2])
    start = c1.date_input("Data inicial", value=date(today.year, 1, 1), key="report_start_date")
    end = c2.date_input("Data final", value=today, key="report_end_date")
    asset_filter = c3.selectbox("Classe de ativo", ASSET_FILTERS, key="report_asset_filter")
    if start > end:
        st.error("A data inicial precisa ser anterior ou igual à data final.")
        return

    try:
        report = build_investment_report(int(st.session_state.user_id), start, end, asset_filter)
    except Exception as exc:
        st.error("Não foi possível montar os relatórios.")
        st.code(str(exc))
        return

    operations = report["operacoes"]
    dividends = report["proventos"]
    fixed = report["renda_fixa"]
    purchases = _sum_column([row for row in operations if row["Operação"] == "COMPRA"], "Total (BRL)")
    purchases += _sum_column([row for row in fixed if row["Movimentação"] == "APLICACAO"], "Valor (R$)")
    sales = _sum_column([row for row in operations if row["Operação"] == "VENDA"], "Total (BRL)")
    sales += _sum_column([row for row in fixed if row["Movimentação"] in {"RESGATE", "AMORTIZACAO"}], "Valor (R$)")
    net_dividends = _sum_column([row for row in dividends if row["Imposto confirmado"] == "Sim"], "Líquido (BRL)")
    known_taxes = _sum_column(
        [row for row in dividends if row["Imposto confirmado"] == "Sim" and row["Pagamento"] is not None],
        "Imposto (BRL)",
    )
    known_taxes += _sum_column([row for row in fixed if row["Movimentação"] == "IMPOSTO"], "Valor (R$)")
    realized = _sum_column([row for row in operations if row["Operação"] == "VENDA"], "Resultado realizado estimado (BRL)")
    realized += _sum_column(fixed, "Resultado realizado registrado (R$)")

    a, b, c, d, e = st.columns(5)
    a.metric("Compras e aplicações", _brl(purchases))
    b.metric("Vendas, resgates e amortizações", _brl(sales))
    c.metric("Proventos líquidos confirmados", _brl(net_dividends))
    d.metric("Impostos registrados", _brl(known_taxes))
    e.metric("Resultado realizado", _brl(realized))
    st.caption(
        "Os totais refletem os lançamentos e impostos armazenados no sistema. "
        "O demonstrativo anual é material de conferência e não substitui a validação dos dados fiscais."
    )

    real_months = [row for row in report["rentabilidade_real_mensal"] if row["Status"] == "Disponível"]
    latest_real = real_months[-1] if real_months else None
    if latest_real:
        r1, r2, r3 = st.columns(3)
        r1.metric("Custo econômico corrigido", _brl(latest_real["Custo econômico corrigido (R$)"]))
        r2.metric("Resultado real das posições", _brl(latest_real["Resultado real das posições (R$)"]))
        r3.metric("Rentabilidade real das posições", f"{latest_real['Rentabilidade real das posições (%)']:.2f}%")
        st.caption(f"Posições abertas em {latest_real['Data']:%d/%m/%Y}, corrigidas pelo IPCA até {latest_real['IPCA corrigido até']}. {report['ipca_status']}.")
    else:
        st.info(report["ipca_status"])

    st.download_button(
        "Exportar relatório completo em Excel",
        data=_workbook_bytes(report),
        file_name=f"relatorio_carteira_{start:%Y%m%d}_{end:%Y%m%d}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="download_full_investment_report",
    )
    st.download_button(
        "Baixar resumo anual em CSV",
        data=pd.DataFrame(report["resumo_anual"]).to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
        file_name=f"resumo_anual_{start.year}_{end.year}.csv",
        mime="text/csv",
        key="download_annual_investment_report_csv",
    )

    tabs = st.tabs(["Visão geral", "Rentabilidade real", "Operações", "Proventos", "Renda fixa", "Resumo anual e pendências"])
    with tabs[0]:
        monthly = pd.DataFrame(report["snapshots"])
        if monthly.empty:
            st.info("Não há snapshots no período. Reconstrua o histórico pela página Auditoria da carteira.")
        else:
            st.subheader("Evolução mensal")
            chart = monthly[["Data", "Patrimônio (R$)", "Custo das posições (R$)"]].set_index("Data")
            st.line_chart(chart, use_container_width=True)
            result_chart = monthly[["Data", "Resultado total (R$)"]].set_index("Data")
            st.line_chart(result_chart, use_container_width=True)
            st.dataframe(monthly, use_container_width=True, hide_index=True)

    with tabs[1]:
        st.subheader("Custo econômico e retorno acima do IPCA")
        st.caption(
            "O custo corrigido é uma medida econômica. Ele permanece separado do custo nominal registrado. "
            "Usa IPCA realizado da BRAPI e projeção manual para competências sem valor realizado; "
            "a fonte aparece na série mensal. Competências ausentes nas duas fontes ficam sinalizadas. "
            "O resultado das posições abertas não inclui vendas, juros ou proventos já realizados."
        )
        real_frame = pd.DataFrame(report["rentabilidade_real_mensal"])
        if real_frame.empty:
            st.info(report["ipca_status"])
        else:
            if real_months:
                chart = pd.DataFrame(real_months)[[
                    "Data", "Custo nominal (R$)", "Custo econômico corrigido (R$)",
                    "Patrimônio em posições (R$)",
                ]].set_index("Data")
                st.line_chart(chart, use_container_width=True)
            st.dataframe(real_frame, use_container_width=True, hide_index=True)
            if report["posicoes_corrigidas"]:
                st.subheader("Posições no último fechamento com IPCA completo")
                st.dataframe(pd.DataFrame(report["posicoes_corrigidas"]), use_container_width=True, hide_index=True)
            else:
                st.warning("Ainda não há um fechamento no período com IPCA e custos completos para todas as posições.")

    with tabs[2]:
        st.subheader("Compras e vendas")
        if operations:
            st.dataframe(pd.DataFrame(operations), use_container_width=True, hide_index=True)
        else:
            st.info("Não há operações no período e classe selecionados.")

    with tabs[3]:
        st.subheader("Proventos")
        if dividends:
            st.dataframe(pd.DataFrame(dividends), use_container_width=True, hide_index=True)
        else:
            st.info("Não há proventos no período e classe selecionados.")

    with tabs[4]:
        st.subheader("Movimentações de renda fixa")
        if fixed:
            st.dataframe(pd.DataFrame(fixed), use_container_width=True, hide_index=True)
        else:
            st.info("Não há movimentações de renda fixa no período e classe selecionados.")

    with tabs[5]:
        st.subheader("Demonstrativo anual para conferência")
        summary = pd.DataFrame(report["resumo_anual"])
        if summary.empty:
            st.info("Não há movimentações com data no período selecionado.")
        else:
            st.dataframe(summary, use_container_width=True, hide_index=True)
        st.caption(
            "Os valores de proventos e impostos são os registrados nas operações. "
            "O resultado de vendas usa custo médio e considera eventos corporativos cadastrados; "
            "vendas com base incompleta ficam sinalizadas nas pendências."
        )
        pending = pd.DataFrame(report["pendencias"])
        if pending.empty:
            st.success("Não foram encontradas pendências de dados neste período.")
        else:
            st.warning(f"{len(pending)} item(ns) precisam de conferência.")
            st.dataframe(pending, use_container_width=True, hide_index=True)
