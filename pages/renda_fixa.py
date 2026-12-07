from datetime import date, timedelta

import pandas as pd
import streamlit as st

from services.fixed_income_service import (
    INDEXERS, MOVEMENT_TYPES, PRODUCTS, add_fixed_income_movement,
    create_fixed_income, delete_fixed_income, list_fixed_income,
    update_debenture_exemption,
)
from services.brapi_fixed_income import clear_fixed_income_api_cache, fetch_macro_series, list_treasury_quotes
from services.ipca_projection_service import (
    delete_ipca_projection, list_ipca_projections, save_ipca_projection,
)


def _money(value) -> str:
    if value is None:
        return "—"
    return f"R$ {float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _percent(value, decimals=2) -> str:
    return "—" if value is None else f"{float(value) * 100:.{decimals}f}%".replace(".", ",")


def _infer_treasury_terms(quote) -> tuple[str, float | None]:
    if quote is None:
        return INDEXERS[0], None
    indexer = {"selic": "SELIC", "ipca": "IPCA+", "prefixado": "Pré-fixado", "igpm": "Outro"}.get(quote.indexer, "Outro")
    return indexer, float(quote.buy_rate) if quote.buy_rate is not None else None


def _load_treasury_catalog():
    return list_treasury_quotes()


def _group_key(item):
    record = item["registro"]
    if record.produto == "Tesouro Direto":
        return ("TESOURO", item.get("tesouro_symbol_calculado") or record.tesouro_symbol or record.tesouro_titulo or record.descricao)
    return (
        record.produto, record.descricao.strip().casefold(),
        (record.emissor or "").strip().casefold(), record.indexador,
        str(record.taxa_percentual or ""), record.data_vencimento,
        bool(record.isento_ir),
    )


def _display_positions(items) -> pd.DataFrame:
    grouped = {}
    for item in items:
        record = item["registro"]
        key = _group_key(item)
        if key not in grouped:
            grouped[key] = {"items": [], "registro": record}
        grouped[key]["items"].append(item)
    rows = []
    for group in grouped.values():
        group_items = group["items"]
        record = group["registro"]
        quantity = sum((item["quantidade"] for item in group_items), 0)
        cost = sum((item["custo_posicao_brl"] for item in group_items), 0)
        def sum_if_complete(field):
            values = [item[field] for item in group_items]
            return sum(values, 0) if all(value is not None for value in values) else None
        rows.append({
            "Identificação": (group_items[0].get("tesouro_titulo_calculado") or record.tesouro_titulo or record.descricao) if record.produto == "Tesouro Direto" else record.descricao,
            "Aplicações": len(group_items),
            "Produto": record.produto,
            "Indexador": record.indexador,
            "Quantidade": float(quantity),
            "Preço médio": float(cost / quantity) if quantity else 0.0,
            "Saldo bruto": float(sum_if_complete("valor_bruto_brl")) if sum_if_complete("valor_bruto_brl") is not None else None,
            "IR estimado": float(sum_if_complete("imposto_estimado_brl")) if sum_if_complete("imposto_estimado_brl") is not None else None,
            "Saldo líquido": float(sum_if_complete("valor_mercado_brl")) if sum_if_complete("valor_mercado_brl") is not None else None,
            "Atualização": max((item["data_cotacao"] for item in group_items if item["data_cotacao"]), default=None) or "—",
            "IPCA projetado manualmente": any(item.get("ipca_projecao_manual", False) for item in group_items),
        })
    return pd.DataFrame(rows)


def _render_applications(uid: int, treasury_prices) -> None:
    mode = st.radio("Ação", ["Cadastrar aplicação", "Posições e movimentações"], horizontal=True, key="rf_mode")
    if mode == "Cadastrar aplicação":
        product = st.selectbox("Produto", PRODUCTS, key="rf_new_product")
        quote_by_symbol = {row.symbol: row for row in treasury_prices}
        title_options = [row.symbol for row in treasury_prices]
        selected_title = None
        selected_symbol = None
        selected_quote = None
        if product == "Tesouro Direto":
            if not title_options:
                st.warning("Não foi possível carregar o catálogo da BRAPI. Confira BRAPI_API_KEY e tente novamente.")
                return
            selected_symbol = st.selectbox(
                "Título do Tesouro Direto", title_options,
                format_func=lambda symbol: quote_by_symbol[symbol].titulo,
                key="rf_tesouro_symbol",
            )
            selected_quote = quote_by_symbol[selected_symbol]
            selected_title = selected_quote.titulo
            if selected_quote:
                st.caption(f"Compra: {_money(selected_quote.buy_price)} · venda: {_money(selected_quote.sell_price)} · referência BRAPI: {selected_quote.base_date or '—'}")
        suggested_indexer, suggested_rate = _infer_treasury_terms(selected_quote)
        default_index = INDEXERS.index(suggested_indexer) if product == "Tesouro Direto" and suggested_indexer in INDEXERS else 0
        selected_indexer = INDEXERS[default_index]

        with st.form("rf_create_form"):
            c1, c2 = st.columns(2)
            description = c1.text_input("Identificação da aplicação", placeholder="Ex.: Reserva de emergência")
            issuer = c2.text_input("Emissor (opcional)")
            c3, c4 = st.columns(2)
            selected_indexer = c3.selectbox("Indexador", INDEXERS, index=default_index, key="rf_new_indexer", disabled=product == "Tesouro Direto")
            rate_default = float(suggested_rate or 0.0) if product == "Tesouro Direto" else 0.0
            rate = c4.number_input("Taxa / percentual", min_value=0.0, value=rate_default, step=0.1, format="%.6f", disabled=product == "Tesouro Direto", help="% CDI: informe o multiplicador (100 = 100% CDI). CDI+/IPCA+: informe o spread anual. Prefixado: informe a taxa anual. Para Tesouro Direto, a taxa é fornecida pela BRAPI.")
            c5, c6, c7 = st.columns(3)
            quantity = c5.number_input("Quantidade", min_value=0.00000001, value=1.0, step=1.0, format="%.10f")
            suggested_price = selected_quote.buy_price if selected_quote and selected_quote.buy_price else 1000.0
            unit_price = c6.number_input("Preço unitário (R$)", min_value=0.00000001, value=float(suggested_price), step=0.01, format="%.10f")
            liquidity = c7.selectbox("Liquidez", ["Diária", "No vencimento", "Carência", "Outra"])
            c8, c9 = st.columns(2)
            application_date = c8.date_input("Data da aplicação", value=date.today(), max_value=date.today())
            maturity_default = selected_quote.maturity_date if selected_quote else None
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
                tesouro_titulo=selected_title, tesouro_symbol=selected_symbol,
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
        projected_titles = [
            item.get("registro").tesouro_titulo or item.get("registro").descricao
            for item in items if item.get("ipca_projecao_manual")
        ]
        if projected_titles:
            st.info(
                "Projeção manual de IPCA usada em: " + ", ".join(projected_titles)
                + ". O IPCA realizado da BRAPI substituirá a projeção no próximo recálculo."
            )
        labels = {
            int(item["registro"].id): (
                f"#{item['registro'].id} · {item['registro'].tesouro_titulo or item['registro'].descricao} · "
                f"aplicação de {item['registro'].data_aplicacao:%d/%m/%Y}"
            ) for item in items
        }
        selected_id = st.selectbox("Aplicação para movimentação", list(labels), format_func=lambda key: labels[key], key="rf_selected")
        selected = next(item for item in items if int(item["registro"].id) == int(selected_id))
        record = selected["registro"]
        if selected.get("calculation_error"):
            st.error(selected["calculation_error"])
        elif record.produto == "Tesouro Direto" and selected["valor_mercado_brl"] is None:
            st.warning("A BRAPI não retornou cotação atual para este título. O valor ficará pendente até a próxima consulta disponível.")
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
                st.caption(f"Valor registrado como aplicação: {_money(amount)}")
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
            st.warning("A exclusão remove as movimentações e reconstrói os fluxos pareados. Investimentos registrados em snapshots salvos não podem ser excluídos.")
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


def _render_ipca_projection_admin(usuario_id: int, is_admin: bool) -> None:
    st.subheader("Projeções mensais de IPCA")
    if is_admin:
        with st.form("rf_ipca_projection_form"):
            competence = st.date_input("Competência", value=date.today().replace(day=1))
            value = st.number_input(
                "IPCA projetado (% no mês)", min_value=-99.999999, max_value=1000.0,
                value=0.0, step=0.01, format="%.6f",
                help="Informe a variação mensal estimada, por exemplo 0,35 para 0,35%.",
            )
            note = st.text_input("Observação (opcional)", max_chars=255)
            save = st.form_submit_button("Salvar projeção global", type="primary")
        if save:
            ok, message = save_ipca_projection(usuario_id, competence, value, note)
            (st.success if ok else st.error)(message)
            if ok:
                st.rerun()
    else:
        st.caption("As projeções são globais e podem ser cadastradas ou corrigidas por um administrador.")

    projections = list_ipca_projections()
    if not projections:
        st.info("Nenhuma projeção manual de IPCA cadastrada.")
        return
    st.dataframe(pd.DataFrame([{
        "Competência": item.competencia.strftime("%m/%Y"),
        "Projeção mensal (%)": float(item.percentual),
        "Observação": item.observacao or "",
        "Atualizada em": item.atualizado_em,
    } for item in projections]), use_container_width=True, hide_index=True)
    if is_admin:
        delete_options = {
            int(item.id): f"{item.competencia:%m/%Y} · {float(item.percentual):.6f}%"
            for item in projections
        }
        selected_id = st.selectbox(
            "Projeção para remover", list(delete_options),
            format_func=lambda key: delete_options[key], key="rf_ipca_projection_delete_select",
        )
        if st.button("Excluir projeção selecionada", key="btn_rf_ipca_projection_delete"):
            ok, message = delete_ipca_projection(usuario_id, int(selected_id))
            (st.success if ok else st.error)(message)
            if ok:
                st.rerun()


def _render_brapi_data(prices, treasury_error: str | None, usuario_id: int, is_admin: bool) -> None:
    st.caption("SELIC, CDI e preços do Tesouro Direto vêm da BRAPI. Projeções de IPCA ainda não divulgado são cadastradas manualmente pela administração e substituídas automaticamente pelo valor realizado da BRAPI. As séries ficam em cache temporário por até 15 minutos.")
    if treasury_error:
        st.warning(treasury_error)
    elif prices:
        st.dataframe(pd.DataFrame([{
            "Título": quote.titulo,
            "Indexador": quote.indexer.upper(),
            "Taxa de compra (% a.a.)": float(quote.buy_rate) if quote.buy_rate is not None else None,
            "Taxa de venda (% a.a.)": float(quote.sell_rate) if quote.sell_rate is not None else None,
            "Preço de compra": float(quote.buy_price) if quote.buy_price is not None else None,
            "Preço de venda": float(quote.sell_price) if quote.sell_price is not None else None,
            "Data-base": quote.base_date or "—",
            "Vencimento": quote.maturity_date or "—",
        } for quote in prices]).style.format({
            "Taxa de compra (% a.a.)": "{:,.6f}%",
            "Taxa de venda (% a.a.)": "{:,.6f}%",
            "Preço de compra": "R$ {:,.4f}",
            "Preço de venda": "R$ {:,.4f}",
        }), use_container_width=True, hide_index=True)
    else:
        st.info("A BRAPI não retornou títulos do Tesouro Direto nesta consulta.")

    st.subheader("Indicadores macroeconômicos")
    try:
        series = fetch_macro_series({"selic", "cdi", "ipca"}, date.today() - timedelta(days=60), date.today())
        labels = {"selic": ("SELIC", "% a.a."), "cdi": ("CDI", "% a.a."), "ipca": ("IPCA", "% no mês")}
        rows = []
        for key, (name, unit) in labels.items():
            points = series.get(key, [])
            if points:
                point = max(points, key=lambda p: (p.date.year, p.date.month, p.date))
                rows.append({
                    "Indicador": name, "Valor": float(point.value), "Unidade": unit,
                    "Data da observação": point.date,
                    "Fonte": "Projeção manual" if point.source == "MANUAL" else "BRAPI",
                    "Situação": "Projetado" if point.estimated else "Publicado",
                })
        if rows:
            st.dataframe(pd.DataFrame(rows).style.format({"Valor": "{:,.4f}%"}), use_container_width=True, hide_index=True)
        else:
            st.warning("Não foram retornadas observações recentes dos indicadores.")
    except Exception as exc:
        st.warning(f"Não foi possível consultar os indicadores econômicos: {exc}")
    _render_ipca_projection_admin(usuario_id, is_admin)


def render_renda_fixa() -> None:
    st.title("Renda fixa")
    st.caption("As aplicações são calculadas pela quantidade, preço unitário e indexador; juros, amortizações e impostos entram nos fluxos e na rentabilidade. O sistema não mantém posição de caixa.")
    st.info("O valor líquido da carteira desconta o IR estimado sobre o ganho acumulado. Imposto efetivamente pago é registrado como movimentação separada. LCI, LCA, CRI e CRA são isentos; debêntures têm a opção de isenção cadastrada pelo usuário.")
    if st.button("Atualizar dados econômicos", key="btn_rf_refresh_brapi"):
        clear_fixed_income_api_cache()
        st.rerun()
    uid = int(st.session_state.user_id)
    try:
        treasury_prices = _load_treasury_catalog()
        treasury_error = None
    except Exception as exc:
        treasury_prices = []
        treasury_error = f"Não foi possível consultar o catálogo do Tesouro Direto na BRAPI: {exc}"
    tab_app, tab_data = st.tabs(["Aplicações", "Indicadores e projeções"])
    with tab_app:
        _render_applications(uid, treasury_prices)
    with tab_data:
        _render_brapi_data(
            treasury_prices, treasury_error, uid,
            bool(st.session_state.get("is_admin", False)),
        )
