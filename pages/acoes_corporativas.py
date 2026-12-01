from datetime import date

import pandas as pd
import streamlit as st

from services.corporate_action_service import (
    ACTION_TYPES,
    create_manual_action,
    list_action_assets,
    list_corporate_actions,
    sync_global_corporate_actions,
    update_bonus_tax_cost,
)


def _money(value, currency: str = "BRL") -> str:
    if value is None:
        return "Pendente"
    prefix = "US$" if currency == "USD" else "R$"
    return f"{prefix} {float(value):,.6f}".replace(",", "X").replace(".", ",").replace("X", ".")


def render_corporate_actions() -> None:
    st.title("Desdobramentos e bonificações")
    st.caption("Eventos são compartilhados por todas as carteiras e ajustam quantidade e preço médio na data de efetivação.")
    uid = int(st.session_state.user_id)
    is_admin = bool(st.session_state.get("is_admin", False))

    if is_admin:
        if st.button("Sincronizar eventos agora", key="btn_sync_corporate_actions", type="primary"):
            with st.spinner("Consultando BRAPI e Business Quant..."):
                try:
                    stats = sync_global_corporate_actions()
                    st.success(
                        f"Ativos: {stats['ativos']} · eventos encontrados: {stats['eventos']} · "
                        f"novos: {stats['criados']} · atualizados: {stats['atualizados']} · "
                        f"ignorados: {stats['ignorados']} · erros: {stats['erros']} · "
                        f"snapshots corrigidos: {stats['snapshots_recalculados']}"
                    )
                except Exception as exc:
                    st.error(f"A sincronização não foi concluída: {exc}")

        assets = list_action_assets()
        if assets:
            asset_options = {int(asset.id): f"{asset.codigo} · {asset.tipo} · {asset.nome or 'sem nome'}" for asset in assets}
            with st.expander("Cadastrar ou corrigir evento manualmente", expanded=False):
                with st.form("corporate_action_manual_form"):
                    asset_id = st.selectbox("Ativo", list(asset_options), format_func=lambda key: asset_options[key])
                    kind = st.selectbox("Tipo", ACTION_TYPES, format_func=lambda value: {
                        "DESDOBRAMENTO": "Desdobramento / split",
                        "GRUPAMENTO": "Grupamento / reverse split",
                        "BONIFICACAO": "Bonificação em ações",
                    }[value])
                    effective = st.date_input("Data de efetivação", value=date.today())
                    com_date = st.date_input("Data COM (necessária para bonificação)", value=None)
                    factor = st.number_input(
                        "Fator de quantidade", min_value=0.000000000001, value=1.1, step=0.01,
                        format="%.12f", help="Ex.: desdobramento 2:1 = 2; bonificação de 10% = 1,10; grupamento 10:1 = 0,10.",
                    )
                    selected_asset = next(asset for asset in assets if int(asset.id) == int(asset_id))
                    currency = selected_asset.moeda
                    cost = None
                    fx = 1.0
                    if kind == "BONIFICACAO":
                        cost = st.number_input(
                            f"Custo atribuído por ação bonificada ({currency})", min_value=0.0,
                            value=0.0, step=0.01, format="%.10f",
                            help="Valor para compor o custo médio fiscal das novas ações. Consulte o documento da companhia.",
                        )
                        if currency == "USD":
                            fx = st.number_input("Câmbio USD/BRL na data do evento", min_value=0.00000001, value=5.0, step=0.01, format="%.8f")
                    note = st.text_area("Referência ou observação", key="corporate_action_note")
                    save = st.form_submit_button("Salvar evento global", type="primary")
                if save:
                    ok, message = create_manual_action(
                        uid, ativo_id=int(asset_id), tipo=kind, data_evento=effective,
                        data_com=com_date, fator=factor, valor_custo_unitario=cost,
                        cambio_brl=fx, observacao=note,
                    )
                    (st.success if ok else st.error)(message)
                    if ok:
                        st.rerun()

        actions = list_corporate_actions()
        pending = [item for item in actions if item.tipo == "BONIFICACAO" and item.valor_custo_unitario is None]
        if pending:
            with st.expander(f"Informar custo fiscal das bonificações pendentes ({len(pending)})", expanded=True):
                options = {int(item.id): f"{item.ativo.codigo} · {item.data_evento:%d/%m/%Y} · fator {item.fator}" for item in pending}
                event_id = st.selectbox("Bonificação", list(options), format_func=lambda key: options[key], key="bonus_pending_event")
                event = next(item for item in pending if int(item.id) == int(event_id))
                cost = st.number_input(
                    f"Custo atribuído por ação bonificada ({event.ativo.moeda})", min_value=0.0,
                    value=0.0, step=0.01, format="%.10f", key="bonus_pending_cost",
                )
                fx = 1.0
                if event.ativo.moeda == "USD":
                    fx = st.number_input("Câmbio USD/BRL na data do evento", min_value=0.00000001, value=5.0, step=0.01, format="%.8f", key="bonus_pending_fx")
                if st.button("Salvar custo fiscal global", key="btn_save_bonus_cost", type="primary"):
                    ok, message = update_bonus_tax_cost(uid, int(event_id), valor_custo_unitario=cost, cambio_brl=fx)
                    (st.success if ok else st.error)(message)
                    if ok:
                        st.rerun()
    else:
        st.info("A sincronização e a manutenção de eventos globais são feitas pela administração. Você pode consultar os dados abaixo.")

    actions = list_corporate_actions()
    if not actions:
        st.info("Nenhum evento corporativo foi carregado para ativos cadastrados.")
        return
    st.dataframe(pd.DataFrame([{
        "Ativo": item.ativo.codigo,
        "Evento": {"DESDOBRAMENTO": "Desdobramento", "GRUPAMENTO": "Grupamento", "BONIFICACAO": "Bonificação"}.get(item.tipo, item.tipo),
        "Data COM": item.data_com or "—",
        "Efetivação": item.data_evento,
        "Fator": float(item.fator),
        "Custo por ação bonificada": _money(item.valor_custo_unitario, item.ativo.moeda) if item.tipo == "BONIFICACAO" else "—",
        "Fonte": item.origem,
    } for item in actions]).style.format({"Fator": "{:,.8f}"}), use_container_width=True, hide_index=True)

