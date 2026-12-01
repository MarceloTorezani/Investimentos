from datetime import date
from pathlib import Path
import re

import pandas as pd
import streamlit as st

from services.fixed_income_service import (
    INDEXERS, INDICATORS, MOVEMENT_TYPES, PRODUCTS,
    add_fixed_income_movement, create_fixed_income, create_indicator_period,
    delete_fixed_income, delete_indicator_period, import_treasury_csv,
    list_fixed_income, list_indicator_periods, list_treasury_prices,
    update_debenture_exemption,
)


def _money(value) -> str:
    if value is None:
        return "—"
    return f"R$ {float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _percent(value, decimals=2) -> str:
    return "—" if value is None else f"{float(value) * 100:.{decimals}f}%".replace(".", ",")


def _infer_treasury_terms(yield_text: str | None) -> tuple[str, float | None]:
    text = yield_text or ""
    values = re.findall(r"\d+[,.]?\d*", text)
    rate = float(values[-1].replace(",", ".")) if values else None
    upper = text.upper()
    if "SELIC" in upper:
        return "SELIC", rate
    if "IPCA" in upper:
        return "IPCA+", rate
    return "Pré-fixado", rate


def _load_treasury_catalog(uid: int):
    return list_treasury_prices()


def _display_positions(items) -> pd.DataFrame:
    rows = []
    for item in items:
        record = item["registro"]
        rows.append({
            "Identificação": record.descricao,
            "Produto": record.produto,
            "Indexador": record.indexador,
            "Título do Tesouro": record.tesouro_titulo or "—",
            "Quantidade": float(item["quantidade"]),
            "Preço médio": float(item["preco_medio"]),
            "Saldo bruto": float(item["valor_bruto_brl"]) if item["valor_bruto_brl"] is not None else None,
            "IR estimado": float(item["imposto_estimado_brl"]) if item["imposto_estimado_brl"] is not None else None,
            "Saldo líquido": float(item["valor_mercado_brl"]) if item["valor_mercado_brl"] is not None else None,
            "Atualização": item["data_cotacao"] or "—",
        })
    return pd.DataFrame(rows)


def _render_applications(uid: int, treasury_prices) -> None:
    mode = st.radio("Ação", ["Cadastrar aplicação", "Posições e movimentações"], horizontal=True, key="rf_mode")
    if mode == "Cadastrar aplicação":
        product = st.selectbox("Produto", PRODUCTS, key="rf_new_product")
        title_options = [row.titulo for row in treasury_prices]
        selected_title = None
        selected_quote = None
        if product == "Tesouro Direto":
            if not title_options:
                st.warning("Importe o arquivo de preços do Tesouro Direto antes de cadastrar aplicações.")
                return
            selected_title = st.selectbox("Título conforme o arquivo oficial", title_options, key="rf_tesouro_titulo")
            selected_quote = next((row for row in treasury_prices if row.titulo == selected_title), None)
            if selected_quote:
                st.caption(f"Preço atual de resgate no arquivo: {_money(selected_quote.preco_resgate)} · importado em {selected_quote.importado_em:%d/%m/%Y %H:%M}")
        suggested_indexer, suggested_rate = _infer_treasury_terms(selected_quote.rendimento_anual if selected_quote else None)
        default_index = INDEXERS.index(suggested_indexer) if product == "Tesouro Direto" and suggested_indexer in INDEXERS else 0
        selected_indexer = INDEXERS[default_index]

        with st.form("rf_create_form"):
            c1, c2 = st.columns(2)
            description = c1.text_input("Identificação da aplicação", placeholder="Ex.: Reserva de emergência")
            issuer = c2.text_input("Emissor (opcional)")
            c3, c4 = st.columns(2)
            selected_indexer = c3.selectbox("Indexador", INDEXERS, index=default_index, key="rf_new_indexer")
            rate_default = float(suggested_rate or 0.0) if product == "Tesouro Direto" else 0.0
            rate = c4.number_input("Taxa / percentual", min_value=0.0, value=rate_default, step=0.1, format="%.6f", help="% CDI: informe o multiplicador (100 = 100% CDI). CDI+/IPCA+: informe o spread anual. Prefixado: informe a taxa anual.")
            c5, c6, c7 = st.columns(3)
            quantity = c5.number_input("Quantidade", min_value=0.00000001, value=1.0, step=1.0, format="%.10f")
            unit_price = c6.number_input("Preço unitário (R$)", min_value=0.00000001, value=float(selected_quote.preco_resgate) if selected_quote else 1000.0, step=0.01, format="%.10f")
            liquidity = c7.selectbox("Liquidez", ["Diária", "No vencimento", "Carência", "Outra"])
            c8, c9 = st.columns(2)
            application_date = c8.date_input("Data da aplicação", value=date.today(), max_value=date.today())
            maturity_default = selected_quote.vencimento if selected_quote else None
            maturity = c9.date_input("Vencimento (opcional)", value=maturity_default, min_value=application_date)
            exempt_debenture = False
            if product == "Debênture":
                exempt_debenture = st.selectbox("Debênture isenta de IR?", [False, True], format_func=lambda value: "Sim" if value else "Não")
            note = st.text_area("Observação (opcional)")
            total = quantity * unit_price
            st.caption(f"Valor inicial calculado: {_money(total)}")
            submitted = st.form_submit_button("Cadastrar aplicação", type="primary", use_container_width=True)
        if submitted:
            ok, message = create_fixed_income(
                uid, descricao=description, produto=product, emissor=issuer,
                indexador=selected_indexer, taxa_percentual=rate if rate else None,
                data_aplicacao=application_date, data_vencimento=maturity,
                liquidez=liquidity, quantidade=quantity, preco_unitario=unit_price,
                observacao=note, isento_ir=exempt_debenture,
                tesouro_titulo=selected_title,
            )
            (st.success if ok else st.error)(message)
            if ok:
                st.rerun()

    else:
        items = list_fixed_income(uid)
        if not items:
            st.info("Ainda não há aplicações de renda fixa cadastradas.")
            return
        st.dataframe(_display_positions(items), use_container_width=True, hide_index=True)
        labels = {int(item["registro"].id): f"#{item['registro'].id} · {item['registro'].descricao}" for item in items}
        selected_id = st.selectbox("Investimento", list(labels), format_func=lambda key: labels[key], key="rf_selected")
        selected = next(item for item in items if int(item["registro"].id) == int(selected_id))
        record = selected["registro"]
        if selected.get("calculation_error"):
            st.error(selected["calculation_error"])
        elif record.produto == "Tesouro Direto" and selected["valor_mercado_brl"] is None:
            st.warning("Este título não está na última importação de preços. Importe um CSV que contenha o título.")
        if selected["imposto_estimado_brl"] is not None:
            st.caption(f"IR estimado no resgate hoje: {_money(selected['imposto_estimado_brl'])} ({_percent(selected['aliquota_ir'])}) · valor líquido considerado na carteira.")
        if record.produto == "Debênture":
            with st.form(f"rf_debenture_exemption_{record.id}"):
                is_exempt = st.selectbox("Debênture isenta de IR?", [False, True], index=1 if record.isento_ir else 0, format_func=lambda value: "Sim" if value else "Não")
                save_exemption = st.form_submit_button("Salvar condição tributária")
            if save_exemption:
                ok, message = update_debenture_exemption(uid, int(record.id), is_exempt)
                (st.success if ok else st.error)(message)
                if ok:
                    st.rerun()

        st.subheader("Registrar movimentação")
        movement_type = st.selectbox(
            "Tipo de movimentação", MOVEMENT_TYPES,
            format_func=lambda value: {
                "APLICACAO": "Aplicação adicional", "RESGATE": "Resgate",
                "JUROS": "Recebimento de juros", "AMORTIZACAO": "Amortização",
                "IMPOSTO": "Imposto pago",
            }[value], key=f"rf_movement_type_{record.id}",
        )
        with st.form(f"rf_movement_form_{record.id}"):
            c1, c2 = st.columns(2)
            movement_date = c1.date_input("Data", value=date.today(), min_value=record.data_aplicacao, max_value=date.today())
            if movement_type == "APLICACAO":
                qty = c2.number_input("Quantidade", min_value=0.00000001, value=1.0, step=1.0, format="%.10f")
                unit = st.number_input("Preço unitário (R$)", min_value=0.00000001, value=100.0, step=0.01, format="%.10f")
                amount = qty * unit
            elif movement_type in {"RESGATE", "AMORTIZACAO"}:
                qty = c2.number_input("Quantidade resgatada/amortizada", min_value=0.00000001, value=1.0, step=1.0, format="%.10f")
                amount = st.number_input("Valor bruto recebido (R$)", min_value=0.01, value=100.0, step=10.0, format="%.2f")
                unit = None
            else:
                qty = None
                unit = None
                amount = c2.number_input("Valor (R$)", min_value=0.01, value=10.0, step=1.0, format="%.2f")
            note = st.text_input("Observação (opcional)")
            if movement_type == "APLICACAO":
                st.caption(f"Valor debitado do caixa: {_money(amount)}")
            submit_movement = st.form_submit_button("Registrar movimentação", use_container_width=True)
        if submit_movement:
            ok, message = add_fixed_income_movement(
                uid, int(record.id), tipo=movement_type, data_movimentacao=movement_date,
                valor=amount if movement_type != "APLICACAO" else None,
                quantidade=qty, preco_unitario=unit, observacao=note,
            )
            (st.success if ok else st.error)(message)
            if ok:
                st.rerun()

        if selected["movimentacoes"]:
            st.subheader("Histórico")
            names = {"APLICACAO": "Aplicação", "RESGATE": "Resgate", "JUROS": "Juros recebidos", "AMORTIZACAO": "Amortização", "IMPOSTO": "Imposto pago"}
            st.dataframe(pd.DataFrame([{
                "Data": m.data_movimentacao,
                "Movimentação": names.get(m.tipo, m.tipo),
                "Quantidade": float(m.quantidade) if m.quantidade is not None else None,
                "Preço unitário": float(m.preco_unitario) if m.preco_unitario is not None else None,
                "Valor": float(m.valor), "Observação": m.observacao or "—",
            } for m in selected["movimentacoes"]]).style.format({"Preço unitário": "R$ {:,.4f}", "Valor": "R$ {:,.2f}"}), use_container_width=True, hide_index=True)
        with st.expander("Excluir investimento"):
            st.warning("A exclusão remove as movimentações e recalcula o caixa. Investimentos registrados em snapshots salvos não podem ser excluídos.")
            with st.form(f"rf_delete_form_{record.id}"):
                confirm = st.checkbox("Confirmo excluir este investimento e seu histórico.", key=f"rf_delete_confirm_{record.id}")
                delete = st.form_submit_button("Excluir investimento")
            if delete:
                if not confirm:
                    st.error("Confirme a exclusão.")
                else:
                    ok, message = delete_fixed_income(uid, int(record.id))
                    (st.success if ok else st.error)(message)
                    if ok:
                        st.rerun()


def _render_indicators(uid: int) -> None:
    st.caption("Informe períodos sem sobreposição. SELIC/CDI: taxa anualizada do intervalo. IPCA: inflação acumulada entre as datas. CDI/SELIC usam capitalização em 252 dias úteis (contagem de segunda a sexta, sem descontar feriados); IPCA é distribuído proporcionalmente no período informado.")
    is_admin = bool(st.session_state.get("is_admin", False))
    if is_admin:
        with st.form("rf_indicator_form"):
            c1, c2, c3 = st.columns(3)
            indicator = c1.selectbox("Indicador", INDICATORS)
            start = c2.date_input("Início do período", value=date.today())
            end = c3.date_input("Fim do período", value=date.today())
            percent = st.number_input("Percentual do período (%)", value=0.0, step=0.01, format="%.8f")
            save = st.form_submit_button("Adicionar período global", type="primary")
        if save:
            ok, message = create_indicator_period(uid, indicador=indicator, data_inicio=start, data_fim=end, percentual=percent)
            (st.success if ok else st.error)(message)
            if ok:
                st.rerun()
    else:
        st.info("Os indicadores são compartilhados por todos os usuários e mantidos pela administração. Esta conta tem acesso somente para consulta.")
    periods = list_indicator_periods(uid)
    if periods:
        st.dataframe(pd.DataFrame([{
            "Indicador": row.indicador, "Início": row.data_inicio,
            "Fim": row.data_fim, "Percentual": float(row.percentual),
        } for row in periods]).style.format({"Percentual": "{:,.8f}%"}), use_container_width=True, hide_index=True)
        labels = {int(row.id): f"{row.indicador} · {row.data_inicio:%d/%m/%Y} a {row.data_fim:%d/%m/%Y} · {float(row.percentual):g}%" for row in periods}
        if is_admin:
            with st.form("rf_delete_indicator_form"):
                selected_id = st.selectbox("Período para corrigir/remover", list(labels), format_func=lambda key: labels[key])
                confirm = st.checkbox("Confirmo excluir o período selecionado.")
                delete = st.form_submit_button("Excluir período")
            if delete:
                if not confirm:
                    st.error("Confirme a exclusão.")
                else:
                    ok, message = delete_indicator_period(uid, int(selected_id))
                    (st.success if ok else st.error)(message)
                    if ok:
                        st.rerun()
    else:
        st.info("Ainda não há períodos globais cadastrados. A administração precisa carregar SELIC, CDI ou IPCA para os cálculos que dependem desses índices.")


def _render_treasury_import(uid: int, prices) -> None:
    st.caption("O arquivo alimenta o catálogo obrigatório de títulos do Tesouro Direto e atualiza a marcação a mercado pelo preço unitário de resgate.")
    if st.session_state.get("is_admin", False):
        uploaded = st.file_uploader("Arquivo rendimento-resgatar.csv", type=["csv"], key="tesouro_csv_upload")
        if uploaded and st.button("Importar preços e atualizar o catálogo", type="primary"):
            ok, message = import_treasury_csv(uid, uploaded.getvalue())
            (st.success if ok else st.error)(message)
            if ok:
                st.rerun()
        sample = Path(__file__).resolve().parents[1] / "data" / "rendimento-resgatar.csv"
        if sample.exists() and st.button("Carregar arquivo padrão do projeto", key="rf_load_default_treasury"):
            ok, message = import_treasury_csv(uid, sample.read_bytes())
            (st.success if ok else st.error)(message)
            if ok:
                st.rerun()
    else:
        st.info("Os preços e o catálogo do Tesouro Direto são globais e carregados pela administração. Esta conta tem acesso somente para consulta.")
    if prices:
        st.caption(f"Última importação: {prices[0].importado_em:%d/%m/%Y %H:%M}")
        st.dataframe(pd.DataFrame([{
            "Título": row.titulo, "Rendimento anual": row.rendimento_anual or "—",
            "Preço unitário de resgate": float(row.preco_resgate),
            "Vencimento": row.vencimento or "—",
        } for row in prices]).style.format({"Preço unitário de resgate": "R$ {:,.4f}"}), use_container_width=True, hide_index=True)
    else:
        st.warning("Nenhum preço do Tesouro Direto foi importado.")


def render_renda_fixa() -> None:
    st.title("Renda fixa")
    st.caption("As aplicações são calculadas pela quantidade, preço unitário e indexador; juros, amortizações e impostos entram no caixa e na rentabilidade.")
    st.info("O valor líquido da carteira desconta o IR estimado sobre o ganho acumulado. Imposto efetivamente pago é registrado como movimentação separada. LCI, LCA, CRI e CRA são isentos; debêntures têm a opção de isenção cadastrada pelo usuário.")
    uid = int(st.session_state.user_id)
    treasury_prices = _load_treasury_catalog(uid)
    tab_app, tab_indicators, tab_treasury = st.tabs(["Aplicações", "Indicadores", "Tesouro Direto"])
    with tab_app:
        _render_applications(uid, treasury_prices)
    with tab_indicators:
        _render_indicators(uid)
    with tab_treasury:
        _render_treasury_import(uid, treasury_prices)
