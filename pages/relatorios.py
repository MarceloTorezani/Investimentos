from datetime import date
from io import BytesIO

import pandas as pd
import streamlit as st

from services.report_service import build_investment_report, report_asset_options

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
    c1, c2, c3, c4, c5 = st.columns([1, 1, 1.1, 1.35, 1.15])
    start = c1.date_input("Data inicial", value=date(today.year, 1, 1), key="report_start_date")
    end = c2.date_input("Data final", value=today, key="report_end_date")
    asset_filter = c3.selectbox("Classe de ativo", ASSET_FILTERS, key="report_asset_filter")
    options = report_asset_options(int(st.session_state.user_id), asset_filter)
    asset_choice = c4.selectbox(
        "Ativo da classe", ["Todos"] + options, key=f"report_asset_{asset_filter}",
    )
    asset_code = asset_choice if asset_choice != "Todos" else None
    provento_date_basis = c5.selectbox(
        "Data dos proventos", ["Pagamento", "Data EX"], key="report_provento_date_basis",
    )
    if start > end:
        st.error("A data inicial precisa ser anterior ou igual à data final.")
        return

    try:
        report = build_investment_report(
            int(st.session_state.user_id), start, end, asset_filter,
            asset_code=asset_code, provento_date_basis=provento_date_basis,
        )
    except Exception as exc:
        st.error("Não foi possível montar os relatórios.")
        st.code(str(exc))
        return

    operations = report["operacoes"]
    dividends = report["proventos"]
    fixed = report["renda_fixa"]
    purchases = _sum_column([row for row in operations if row["Operação"] == "COMPRA"], "Total (BRL)")
    purchases += _sum_column([row for row in fixed if row["Movimentação"] == "APLICACAO"], "Valor (R$)")
    latest_snapshot = report["snapshots"][-1] if report["snapshots"] else None
    latest_real_row = next((
        row for row in reversed(report["rentabilidade_real_mensal"])
        if row.get("Rentabilidade real anualizada (%)") is not None
    ), None)
    a, b, c, d, e, f, g = st.columns(7)
    a.metric("Patrimônio", _brl(latest_snapshot["Patrimônio (R$)"]) if latest_snapshot else "—")
    b.metric("Custo das compras/aplicações", _brl(purchases))
    c.metric("Proventos líquidos recebidos", _brl(report["proventos_liquidos_periodo"]))
    d.metric(
        "Rentabilidade anualizada",
        f"{latest_snapshot['Rentabilidade anualizada (%)']:.2f}%"
        if latest_snapshot and latest_snapshot.get("Rentabilidade anualizada (%)") is not None else "—",
    )
    e.metric(
        "Rentabilidade anualizada acima da inflação",
        f"{latest_real_row['Rentabilidade real anualizada (%)']:.2f}%"
        if latest_real_row and latest_real_row.get("Rentabilidade real anualizada (%)") is not None else "—",
    )
    current_month = report["mes_atual"]
    f.metric(
        "Ganho absoluto no mês atual",
        _brl(current_month["ganho_brl"]) if current_month.get("ganho_brl") is not None else "—",
        help=(f"Até {current_month['data']:%d/%m/%Y}; desconta compras/aplicações e considera vendas e proventos como retiradas."
              if current_month.get("data") else "Requer snapshot do mês atual e um snapshot anterior para comparação."),
    )
    g.metric(
        "Ganho percentual no mês atual",
        f"{current_month['rentabilidade_pct']:.2f}%"
        if current_month.get("rentabilidade_pct") is not None else "—",
        help="Retorno acumulado no mês derivado da XIRR do período.",
    )
    st.caption(
        "Os totais refletem os lançamentos e impostos armazenados no sistema. "
        "O demonstrativo anual é material de conferência e não substitui a validação dos dados fiscais."
    )

    real_months = [row for row in report["rentabilidade_real_mensal"] if row["Status"] == "Disponível"]
    latest_real = real_months[-1] if real_months else None
    if latest_real:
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
            st.subheader("Evolução da carteira")
            chart = monthly[[
                "Data", "Patrimônio (R$)", "Custo das posições - proventos (R$)",
            ]].set_index("Data")
            st.line_chart(chart, use_container_width=True)
            columns = [
                "Data", "Patrimônio (R$)", "Proventos recebidos (líquido) (R$)",
                "Resultado realizado (R$)", "Resultado não realizado (R$)",
                "Resultado total (R$)", "Rentabilidade (%)", "Rentabilidade Total (%)",
                "Rentabilidade anualizada (%)",
            ]
            st.dataframe(monthly[columns], use_container_width=True, hide_index=True)
            st.caption("Rentabilidade e rentabilidade total são retornos do período obtidos pela XIRR; a anualizada é a própria taxa XIRR.")

    with tabs[1]:
        st.subheader("Custo econômico e retorno acima do IPCA")
        st.caption(
            "O custo corrigido é uma medida econômica. Ele permanece separado do custo nominal registrado. "
            "Usa IPCA realizado da BRAPI e projeção manual para competências sem valor realizado; "
            "a fonte aparece na série mensal. Competências ausentes nas duas fontes ficam sinalizadas. "
            "Os proventos líquidos recebidos são somados ao resultado real e também corrigidos pelo IPCA."
        )
        real_frame = pd.DataFrame(report["rentabilidade_real_mensal"])
        if real_frame.empty:
            st.info(report["ipca_status"])
        else:
            if real_months:
                chart = pd.DataFrame(real_months)[[
                    "Data", "Patrimônio em posições (R$)",
                    "Custo nominal menos proventos (R$)",
                    "Custo econômico corrigido menos proventos corrigidos (R$)",
                ]].set_index("Data")
                st.line_chart(chart, use_container_width=True)
            real_columns = [
                "Data", "Patrimônio em posições (R$)", "Custo econômico corrigido (R$)",
                "Rentabilidade real (%)", "Rentabilidade real anualizada (%)",
            ]
            st.dataframe(real_frame[real_columns], use_container_width=True, hide_index=True)
            st.caption("Rentabilidade real total e anualizada usam XIRR com os fluxos e valores finais corrigidos pelo IPCA.")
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
            dividend_frame = pd.DataFrame(dividends)
            dividend_frame = dividend_frame[
                dividend_frame["Data"].notna() & dividend_frame["Líquido (BRL)"].notna()
            ].copy()
            if not dividend_frame.empty:
                dividend_frame["Ano"] = pd.to_datetime(dividend_frame["Data"]).dt.year
                dividend_frame["Mês"] = pd.to_datetime(dividend_frame["Data"]).dt.month
                monthly_dividends = dividend_frame.groupby(["Ano", "Mês"], as_index=False)["Líquido (BRL)"].sum()
                years = sorted(int(year) for year in monthly_dividends["Ano"].unique())
                full_months = pd.MultiIndex.from_product(
                    [years, range(1, 13)], names=["Ano", "Mês"],
                ).to_frame(index=False)
                monthly_dividends = full_months.merge(
                    monthly_dividends, on=["Ano", "Mês"], how="left",
                ).fillna({"Líquido (BRL)": 0.0})
                try:
                    import altair as alt

                    chart = alt.Chart(monthly_dividends).mark_bar().encode(
                        x=alt.X("Mês:O", sort=list(range(1, 13)), title="Mês"),
                        xOffset="Ano:N",
                        y=alt.Y("Líquido (BRL):Q", title="Proventos líquidos (R$)"),
                        color=alt.Color("Ano:N", title="Ano"),
                        tooltip=["Ano:N", "Mês:O", alt.Tooltip("Líquido (BRL):Q", format=",.2f")],
                    )
                    st.altair_chart(chart, use_container_width=True)
                except Exception:
                    st.bar_chart(
                        monthly_dividends.pivot(index="Mês", columns="Ano", values="Líquido (BRL)").fillna(0),
                        use_container_width=True,
                    )

                cost_by_month = {row["Data"].strftime("%Y-%m"): row for row in report["snapshots"]}
                real_by_month = {row["Data"].strftime("%Y-%m"): row for row in report["rentabilidade_real_mensal"]}
                monthly_rows = []
                for (year, month), group in dividend_frame.groupby(["Ano", "Mês"]):
                    month_key = f"{year:04d}-{month:02d}"
                    monthly_net = float(group["Líquido (BRL)"].sum())
                    nominal_cost_row = cost_by_month.get(month_key)
                    real_cost_row = real_by_month.get(month_key)
                    nominal_cost = nominal_cost_row.get("Custo das posições (R$)") if nominal_cost_row else None
                    real_cost = real_cost_row.get("Custo econômico corrigido (R$)") if real_cost_row else None
                    monthly_rows.append({
                        f"Mês ({provento_date_basis})": date(int(year), int(month), 1),
                        "Proventos líquidos (R$)": monthly_net,
                        "Custo da posição (R$)": nominal_cost,
                        "Custo real (R$)": real_cost,
                        "Dividend on Cost (%)": monthly_net / nominal_cost * 100 if nominal_cost and nominal_cost > 0 else None,
                        "Dividend on Cost real (%)": monthly_net / real_cost * 100 if real_cost and real_cost > 0 else None,
                    })
                st.dataframe(pd.DataFrame(monthly_rows), use_container_width=True, hide_index=True)
            else:
                st.info("Não há proventos com valor líquido convertido em BRL para o filtro escolhido.")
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
