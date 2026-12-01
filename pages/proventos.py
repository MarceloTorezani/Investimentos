from datetime import date, timedelta

import pandas as pd
import streamlit as st

from database.proventos_models import Provento
from services.provento_sync_service import backfill_proventos, last_sync, sync_proventos
from services.provento_service import (
    PROVENTO_TYPES,
    create_provento,
    create_reinvestment,
    delete_provento,
    delete_reinvestment,
    get_provento,
    get_reinvested_total,
    get_user_assets,
    list_buy_operations,
    list_proventos,
    list_reinvestments,
    list_sync_audits,
    proventos_summary,
    update_provento,
)
from services.provento_tax import prescribed_tax_rate, resolve_provento_dates


def _brl(value) -> str:
    return f"R$ {float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _render_summary():
    s = proventos_summary(int(st.session_state.user_id))
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Bruto BRL conhecido", _brl(s["bruto"]))
    c2.metric("Impostos confirmados", _brl(s["imposto"]))
    c3.metric("Líquido BRL confirmado", _brl(s["liquido"]))
    c4.metric("Reinvestido", _brl(s["reinvestido"]))
    c5.metric("Disponível", _brl(s["disponivel"]))
    if s["sem_imposto_confirmado"] or s["sem_cambio"]:
        st.warning(
            f"Há {s['sem_imposto_confirmado']} provento(s) pago(s) sem imposto confirmado e "
            f"{s['sem_cambio']} evento(s) em USD sem câmbio histórico. Esses valores não entram no líquido confirmado."
        )


def _render_new():
    uid = int(st.session_state.user_id)
    assets = get_user_assets(uid)
    if not assets:
        st.info("Cadastre pelo menos uma compra em Aportes antes de registrar proventos.")
        return
    options = {f"{a.codigo} — {a.nome or a.tipo}": a for a in assets}
    with st.form("novo_provento_form"):
        c1, c2, c3 = st.columns(3)
        label = c1.selectbox("Ativo", list(options.keys()), key="provento_ativo")
        tipo = c2.selectbox("Tipo de provento", list(PROVENTO_TYPES.keys()), format_func=lambda x: PROVENTO_TYPES[x], key="provento_tipo")
        pagamento = c3.date_input("Data de pagamento", value=date.today(), max_value=date.today(), key="provento_pagamento")
        c4, c5, c6 = st.columns(3)
        data_com = c4.date_input("Data COM (opcional)", value=None, key="provento_com")
        data_ex = c5.date_input("Data EX (opcional)", value=None, key="provento_ex")
        qtd = c6.number_input("Quantidade-base (opcional)", min_value=0.0, value=0.0, step=1.0, format="%.8f", key="provento_qtd")
        c7, c8, c9 = st.columns(3)
        rate = c7.number_input("Valor por unidade (opcional)", min_value=0.0, value=0.0, step=0.01, format="%.8f", key="provento_rate")
        currency = options[label].moeda or "BRL"
        symbol = "US$" if currency == "USD" else "R$"
        bruto = c8.number_input(f"Valor bruto ({symbol})", min_value=0.01, value=100.0, step=0.01, format="%.2f", key="provento_bruto")
        imposto = c9.number_input(f"Imposto ({symbol}, regra automática quando aplicável)", min_value=0.0, value=0.0, step=0.01, format="%.2f", key="provento_imposto")
        resolved_com, _ = resolve_provento_dates(data_com, data_ex, options[label].mercado)
        auto_rate = prescribed_tax_rate(options[label].tipo, tipo, resolved_com)
        if auto_rate is not None:
            st.caption(f"Alíquota aplicada automaticamente: {auto_rate * 100:.2f}%. O líquido em BRL depende do câmbio histórico quando o ativo é internacional.")
        else:
            st.caption("Informe o imposto manualmente quando não houver regra automática. Para JCP de ações, informe a Data COM ou a Data EX.")
        obs = st.text_area("Observação", key="provento_obs")
        submitted = st.form_submit_button("Registrar provento", key="btn_registrar_provento", type="primary", use_container_width=True)
    if submitted:
        ok, msg = create_provento(
            uid, options[label].id, tipo,
            data_com if data_com else None, data_ex if data_ex else None,
            pagamento, qtd or None, rate or None, bruto, imposto, obs,
        )
        (st.success if ok else st.error)(msg)
        if ok:
            st.rerun()


def _proventos_table(items):
    rows = []
    for p in items:
        reinv = get_reinvested_total(int(st.session_state.user_id), int(p.id))
        rows.append({
            "ID": p.id,
            "Pagamento": p.data_pagamento.strftime("%d/%m/%Y") if p.data_pagamento else "Pendente",
            "Ativo": p.ativo.codigo,
            "Tipo": PROVENTO_TYPES.get(p.tipo, p.tipo),
            "Moeda": p.moeda,
            "Bruto (orig.)": float(p.valor_bruto),
            "Bruto BRL": float(p.valor_bruto_brl) if p.valor_bruto_brl is not None else None,
            "Imposto (orig.)": float(p.imposto),
            "Imposto confirmado": "Sim" if p.imposto_confirmado else "Não",
            "Líquido BRL confirmado": float(p.valor_liquido_brl) if p.valor_liquido_brl is not None else None,
            "Reinvestido": float(reinv),
            "Disponível BRL": float(p.valor_liquido_brl - reinv) if p.valor_liquido_brl is not None and p.imposto_confirmado else None,
            "Origem": p.origem,
            "Status": "Pago" if p.status == "PAGO" else "Pendente",
        })
    return pd.DataFrame(rows)


def _render_manage():
    uid = int(st.session_state.user_id)
    items = list_proventos(uid)
    if not items:
        st.info("Nenhum provento cadastrado.")
        return
    st.dataframe(_proventos_table(items).style.format({
        "Bruto (orig.)": "{:,.4f}", "Bruto BRL": "R$ {:,.2f}",
        "Imposto (orig.)": "{:,.4f}", "Líquido BRL confirmado": "R$ {:,.2f}",
        "Reinvestido": "R$ {:,.2f}", "Disponível BRL": "R$ {:,.2f}",
    }, na_rep="—"), use_container_width=True, hide_index=True)

    choices = {p.id: p for p in items}
    selected_id = st.selectbox("Provento", list(choices.keys()), format_func=lambda x: f"#{x} | {(choices[x].data_pagamento.strftime('%d/%m/%Y') if choices[x].data_pagamento else 'Pendente')} | {choices[x].ativo.codigo} | {PROVENTO_TYPES.get(choices[x].tipo, choices[x].tipo)}", key="select_provento_edicao")
    selected = get_provento(uid, int(selected_id))
    if not selected:
        return

    with st.expander("Editar provento", expanded=True):
        with st.form(f"editar_provento_form_{selected.id}"):
            tipo = st.selectbox("Tipo", list(PROVENTO_TYPES.keys()), index=list(PROVENTO_TYPES.keys()).index(selected.tipo), format_func=lambda x: PROVENTO_TYPES[x], key=f"edit_prov_tipo_{selected.id}")
            c1, c2, c3 = st.columns(3)
            data_com = c1.date_input("Data COM", value=selected.data_com, key=f"edit_prov_com_{selected.id}")
            data_ex = c2.date_input("Data EX", value=selected.data_ex, key=f"edit_prov_ex_{selected.id}")
            status = c3.selectbox("Status", ["PAGO", "PENDENTE"], index=0 if selected.status == "PAGO" else 1, format_func=lambda x: "Pago" if x == "PAGO" else "Pendente", key=f"edit_prov_status_{selected.id}")
            has_payment_date = st.checkbox("Informar data de pagamento", value=selected.data_pagamento is not None, key=f"edit_prov_has_payment_{selected.id}")
            pagamento = st.date_input("Data de pagamento", value=selected.data_pagamento or date.today(), min_value=date(1990, 1, 1), max_value=date.today() + timedelta(days=3650), key=f"edit_prov_pag_{selected.id}") if has_payment_date else None
            c4, c5, c6 = st.columns(3)
            qtd = c4.number_input("Quantidade-base", min_value=0.0, value=float(selected.quantidade_base or 0), step=1.0, format="%.8f", key=f"edit_prov_qtd_{selected.id}")
            rate = c5.number_input("Valor por unidade", min_value=0.0, value=float(selected.valor_por_unidade or 0), step=0.01, format="%.8f", key=f"edit_prov_rate_{selected.id}")
            bruto = c6.number_input(f"Valor bruto ({selected.moeda})", min_value=0.01, value=float(selected.valor_bruto), step=0.01, format="%.2f", key=f"edit_prov_bruto_{selected.id}")
            imposto = st.number_input(f"Imposto ({selected.moeda}, regra automática quando aplicável)", min_value=0.0, value=float(selected.imposto), step=0.01, format="%.4f", key=f"edit_prov_imp_{selected.id}")
            resolved_com, _ = resolve_provento_dates(data_com, data_ex, selected.ativo.mercado)
            auto_rate = prescribed_tax_rate(selected.ativo.tipo, tipo, resolved_com)
            if auto_rate is not None:
                st.caption(f"Alíquota aplicada automaticamente ao salvar: {auto_rate * 100:.2f}%.")
            tax_confirmed = st.checkbox("Confirmei o imposto/valor líquido para este evento", value=selected.imposto_confirmado, key=f"edit_prov_tax_confirmed_{selected.id}")
            st.caption(f"Moeda original: {selected.moeda} | Câmbio histórico USD/BRL: {float(selected.cambio_brl):.6f}" if selected.cambio_brl else f"Moeda original: {selected.moeda} | Câmbio histórico ainda indisponível")
            obs = st.text_area("Observação", value=selected.observacao or "", key=f"edit_prov_obs_{selected.id}")
            save = st.form_submit_button("Salvar alteração", key=f"btn_salvar_provento_{selected.id}", type="primary", use_container_width=True)
        if save:
            ok, msg = update_provento(uid, int(selected.id), tipo=tipo, data_com=data_com, data_ex=data_ex, data_pagamento=pagamento, status=status, quantidade_base=qtd or None, valor_por_unidade=rate or None, valor_bruto=bruto, imposto=imposto, imposto_confirmado=tax_confirmed, observacao=obs.strip() or None)
            (st.success if ok else st.error)(msg)
            if ok:
                st.rerun()

        reinv_total = get_reinvested_total(uid, int(selected.id))
        disponivel_brl = (selected.valor_liquido_brl - reinv_total) if selected.valor_liquido_brl is not None and selected.imposto_confirmado else None
        st.caption(f"Provento: {float(selected.valor_bruto):,.4f} {selected.moeda} | Bruto BRL: {_brl(selected.valor_bruto_brl) if selected.valor_bruto_brl is not None else 'sem câmbio'} | Líquido BRL confirmado: {_brl(selected.valor_liquido_brl) if disponivel_brl is not None else 'pendente de confirmação'}")
        with st.form(f"delete_provento_form_{selected.id}"):
            confirm = st.checkbox("Confirmo a exclusão permanente deste provento.", key=f"confirm_delete_provento_{selected.id}")
            delete = st.form_submit_button("Excluir provento", key=f"btn_delete_provento_{selected.id}", use_container_width=True)
        if delete:
            if not confirm:
                st.error("Marque a confirmação antes de excluir.")
            else:
                ok, msg = delete_provento(uid, int(selected.id))
                (st.success if ok else st.error)(msg)
                if ok:
                    st.session_state.pop("select_provento_edicao", None)
                    st.rerun()


def _render_reinvest():
    uid = int(st.session_state.user_id)
    items = [p for p in list_proventos(uid) if p.status == "PAGO" and p.imposto_confirmado and p.valor_liquido_brl is not None and p.valor_liquido_brl - get_reinvested_total(uid, p.id) > 0]
    if not items:
        st.info("Não há proventos líquidos disponíveis para reinvestimento.")
        return
    prov_map = {p.id: p for p in items}
    prov_id = st.selectbox("Provento de origem", list(prov_map.keys()), format_func=lambda x: f"#{x} | {prov_map[x].ativo.codigo} | disponível {_brl(prov_map[x].valor_liquido_brl - get_reinvested_total(uid, x))}", key="select_provento_reinvestir")
    p = prov_map[prov_id]
    available = p.valor_liquido_brl - get_reinvested_total(uid, p.id)
    buys = list_buy_operations(uid)
    op_map = {o.id: o for o in buys}
    op_choice = st.selectbox("Operação de compra vinculada (opcional)", [None] + list(op_map.keys()), format_func=lambda x: "Sem vínculo" if x is None else f"#{x} | {op_map[x].data_operacao.strftime('%d/%m/%Y')} | {op_map[x].ativo.codigo} | {_brl(op_map[x].valor_total * op_map[x].cambio_brl)}", key="select_operacao_reinvestimento")
    with st.form("novo_reinvestimento_form"):
        c1, c2 = st.columns(2)
        data = c1.date_input("Data do reinvestimento", value=date.today(), max_value=date.today(), key="reinv_data")
        value = c2.number_input("Valor reinvestido (R$)", min_value=0.01, max_value=float(available), value=min(100.0, float(available)), step=0.01, format="%.2f", key="reinv_valor")
        obs = st.text_area("Observação", key="reinv_obs")
        submit = st.form_submit_button("Registrar reinvestimento", key="btn_registrar_reinvestimento", type="primary", use_container_width=True)
    if submit:
        ok, msg = create_reinvestment(uid, p.id, data, value, op_choice, obs)
        (st.success if ok else st.error)(msg)
        if ok:
            st.rerun()

    reinvs = list_reinvestments(uid)
    if reinvs:
        data = []
        for r in reinvs:
            data.append({
                "ID": r.id, "Data": r.data_reinvestimento.strftime("%d/%m/%Y"),
                "Provento": f"#{r.provento_id}", "Ativo": r.provento.ativo.codigo,
                "Operação": f"#{r.operacao_id}" if r.operacao_id else "-",
                "Valor": float(r.valor_reinvestido),
            })
        st.dataframe(pd.DataFrame(data).style.format({"Valor": "R$ {:,.2f}"}, na_rep="—"), use_container_width=True, hide_index=True)
        selected_reinv = st.selectbox("Reinvestimento para excluir", [r.id for r in reinvs], format_func=lambda x: f"#{x}", key="select_reinvestimento_excluir")
        with st.form("delete_reinvestment_form"):
            confirm = st.checkbox("Confirmo a exclusão deste reinvestimento.", key="confirm_delete_reinvestimento")
            delete = st.form_submit_button("Excluir reinvestimento", key="btn_delete_reinvestimento", use_container_width=True)
        if delete:
            if not confirm:
                st.error("Marque a confirmação antes de excluir.")
            else:
                ok, msg = delete_reinvestment(uid, int(selected_reinv))
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()


def render_proventos() -> None:
    st.title("Proventos")
    st.caption("Dividendos, JCP, rendimentos de FIIs e reinvestimentos. O vínculo é sempre feito pelo usuario_id da conta logada.")
    _render_summary()
    with st.expander("Sincronização automática", expanded=False):
        log = last_sync()
        if log:
            data_log = log.finalizado_em.strftime("%d/%m/%Y %H:%M") if log.finalizado_em else "Em execução"
            st.caption(
                f"Última execução: {data_log} | Status: {log.status} | "
                f"Novos: {log.proventos_criados} | Atualizados: {log.proventos_atualizados} | "
                f"Manuais conciliados: {log.manuais_conciliados} | Legados: {log.legados_conciliados} | Erros: {log.erros}"
            )
            if log.mensagem:
                st.caption(log.mensagem)
        else:
            st.caption("Nenhuma sincronização registrada.")
        if st.button("Sincronizar proventos agora", key="btn_sync_proventos_now", use_container_width=True):
            with st.spinner("Consultando BRAPI e Business Quant..."):
                try:
                    stats = sync_proventos()
                    st.success(f"Concluída: novos {stats.proventos_criados}; atualizados {stats.proventos_atualizados}; manuais conciliados {stats.manuais_conciliados}; legados conciliados {stats.legados_conciliados}; erros {stats.erros}.")
                except Exception as exc:
                    st.error(f"Falha na sincronização: {exc}")
        st.markdown("#### Recuperar histórico desde a primeira compra")
        st.caption("A rotina consulta o histórico completo de cada ativo, reconstrói a posição na data-com/data-ex e concilia com registros manuais e legados. Reprocessar é seguro: não apaga lançamentos manuais nem duplica eventos.")
        dry_run = st.checkbox("Simular primeiro (não grava proventos)", value=True, key="historico_proventos_dry_run")
        if st.button("Simular recuperação histórica" if dry_run else "Importar/reprocessar histórico", key="btn_backfill_proventos", type="primary", use_container_width=True):
            with st.spinner("Consultando o histórico completo... pode levar alguns minutos."):
                try:
                    stats = backfill_proventos(usuario_id=int(st.session_state.user_id), dry_run=dry_run)
                    st.success(
                        f"Ativos: {stats.ativos_consultados}; eventos: {stats.eventos_consultados}; "
                        f"novos: {stats.proventos_criados}; atualizados: {stats.proventos_atualizados}; "
                        f"manuais conciliados: {stats.manuais_conciliados}; legados conciliados: {stats.legados_conciliados}; "
                        f"ignorados: {stats.eventos_ignorados}; erros: {stats.erros}."
                    )
                    if dry_run:
                        st.caption("Desmarque a simulação e execute novamente para gravar.")
                except Exception as exc:
                    st.error(f"Falha na recuperação histórica: {exc}")
        with st.expander("Últimos eventos de auditoria da sincronização", expanded=False):
            audit_items = list_sync_audits(int(st.session_state.user_id), limit=100)
            if audit_items:
                st.dataframe(pd.DataFrame([{
                    "Data/hora": a.criado_em.strftime("%d/%m/%Y %H:%M:%S"),
                    "Ativo ID": a.ativo_id,
                    "Provento ID": a.provento_id,
                    "Origem": a.origem,
                    "Ação": a.acao,
                    "Detalhe": a.detalhes,
                } for a in audit_items]), use_container_width=True, hide_index=True)
            else:
                st.info("Ainda não há eventos de auditoria da sincronização.")
    st.divider()
    tab_new, tab_manage, tab_reinv = st.tabs(["➕ Novo provento", "📋 Ver e editar", "♻️ Reinvestimentos"])
    with tab_new:
        _render_new()
    with tab_manage:
        _render_manage()
    with tab_reinv:
        _render_reinvest()
