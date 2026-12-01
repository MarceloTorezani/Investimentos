from datetime import date

import pandas as pd
import streamlit as st

from services.investment_service import (
    ASSET_TYPES,
    create_operation,
    get_operation,
    list_operations,
    update_operation,
    delete_operation,
    list_operation_audit,
    list_audit_history,
)


def _money(value, currency: str) -> str:
    symbol = "R$" if currency == "BRL" else "US$"
    return f"{symbol} {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _asset_label(tipo_code: str) -> str:
    mapping = {value[0]: key for key, value in ASSET_TYPES.items()}
    return mapping.get(tipo_code, "Ação Nacional")


def _operation_table(operations):
    data = []
    for op in operations:
        data.append(
            {
                "ID": op.id,
                "Data": op.data_operacao.strftime("%d/%m/%Y"),
                "Operação": op.tipo,
                "Ativo": op.ativo.codigo,
                "Tipo": _asset_label(op.ativo.tipo),
                "Qtd.": float(op.quantidade),
                "Preço": _money(float(op.preco_unitario), op.moeda),
                "Taxas": _money(float(op.taxas), op.moeda),
                "Câmbio": f"R$ {float(op.cambio_brl):,.4f}".replace(",", "X").replace(".", ",").replace("X", ".") if op.moeda == "USD" else "-",
                "Total": _money(float(op.valor_total), op.moeda),
            }
        )
    return pd.DataFrame(data)


def _render_operation_form(*, form_key: str, title: str, initial=None):
    is_edit = initial is not None
    initial_type = _asset_label(initial.ativo.tipo) if is_edit else "Ação Nacional"
    initial_operation = initial.tipo if is_edit else "COMPRA"
    initial_date = initial.data_operacao if is_edit else date.today()
    initial_code = initial.ativo.codigo if is_edit else ""
    initial_name = initial.ativo.nome if is_edit and initial.ativo.nome else ""
    initial_qty = float(initial.quantidade) if is_edit else 1.0
    initial_price = float(initial.preco_unitario) if is_edit else 10.0
    initial_fees = float(initial.taxas) if is_edit else 0.0
    initial_fx = float(initial.cambio_brl) if is_edit else 5.0
    initial_note = initial.observacao if is_edit and initial.observacao else ""

    with st.form(form_key, clear_on_submit=False):
        c1, c2, c3 = st.columns(3)
        tipo_label = c1.selectbox(
            "Tipo de investimento",
            list(ASSET_TYPES.keys()),
            index=list(ASSET_TYPES.keys()).index(initial_type),
            key=f"{form_key}_tipo",
        )
        tipo_operacao = c2.selectbox(
            "Operação",
            ["COMPRA", "VENDA"],
            index=["COMPRA", "VENDA"].index(initial_operation),
            key=f"{form_key}_operacao",
        )
        data_operacao = c3.date_input(
            "Data",
            value=initial_date,
            max_value=date.today(),
            key=f"{form_key}_data",
        )

        c4, c5 = st.columns([1, 2])
        codigo = c4.text_input(
            "Sigla / ticker",
            value=initial_code,
            placeholder="Ex.: PETR4, HGLG11, AAPL, AAPL34",
            key=f"{form_key}_codigo",
        ).upper()
        nome = c5.text_input(
            "Nome do ativo (opcional)",
            value=initial_name,
            placeholder="Ex.: Petrobras PN",
            key=f"{form_key}_nome",
        )

        c6, c7, c8 = st.columns(3)
        quantidade = c6.number_input(
            "Quantidade",
            min_value=0.00000001,
            value=initial_qty,
            step=1.0,
            format="%.8f",
            key=f"{form_key}_quantidade",
        )
        moeda = ASSET_TYPES[tipo_label][2]
        preco_label = f"Preço unitário ({'R$' if moeda == 'BRL' else 'US$'})"
        preco = c7.number_input(
            preco_label,
            min_value=0.00000001,
            value=initial_price,
            step=0.01,
            format="%.8f",
            key=f"{form_key}_preco",
        )
        taxas = c8.number_input(
            f"Taxas ({'R$' if moeda == 'BRL' else 'US$'})",
            min_value=0.0,
            value=initial_fees,
            step=0.01,
            format="%.8f",
            key=f"{form_key}_taxas",
        )

        cambio = 1.0
        if tipo_label in {"Stock Americana", "ETF Internacional"}:
            cambio = st.number_input(
                "Câmbio USD/BRL da operação",
                min_value=0.00000001,
                value=initial_fx,
                step=0.01,
                format="%.8f",
                key=f"{form_key}_cambio",
                help="Usado para preservar o valor da operação em reais para análises futuras.",
            )

        observacao = st.text_area(
            "Observação",
            value=initial_note,
            placeholder="Opcional",
            key=f"{form_key}_observacao",
        )
        submitted = st.form_submit_button(
            "Atualizar operação" if is_edit else "Salvar operação",
            key=f"{form_key}_submit",
            type="primary",
            use_container_width=True,
        )

    return submitted, {
        "tipo_label": tipo_label,
        "codigo": codigo,
        "nome": nome,
        "tipo_operacao": tipo_operacao,
        "data_operacao": data_operacao,
        "quantidade": quantidade,
        "preco_unitario": preco,
        "taxas": taxas,
        "cambio_brl": cambio,
        "observacao": observacao,
    }


def _render_nova_operacao():
    st.subheader("Nova operação")
    submitted, payload = _render_operation_form(form_key="nova_operacao_form", title="Nova operação")
    if submitted:
        ok, message = create_operation(usuario_id=int(st.session_state.user_id), **payload)
        (st.success if ok else st.error)(message)
        if ok:
            st.rerun()


def _render_consultar_editar():
    st.subheader("Consultar e editar aportes")
    operations = list_operations(int(st.session_state.user_id), limit=500)
    if not operations:
        st.info("Nenhuma operação cadastrada ainda.")
        return

    # Filtros da consulta
    f1, f2, f3 = st.columns([1.2, 1.2, 2])
    tipos = ["Todos"] + list(ASSET_TYPES.keys())
    filtro_tipo = f1.selectbox("Filtrar por tipo", tipos, key="filtro_aportes_tipo")
    filtro_op = f2.selectbox("Filtrar por operação", ["Todas", "COMPRA", "VENDA"], key="filtro_aportes_operacao")
    tickers = sorted({op.ativo.codigo for op in operations})
    filtro_ticker = f3.selectbox("Filtrar por ativo", ["Todos"] + tickers, key="filtro_aportes_ticker")

    filtered = []
    for op in operations:
        if filtro_tipo != "Todos" and _asset_label(op.ativo.tipo) != filtro_tipo:
            continue
        if filtro_op != "Todas" and op.tipo != filtro_op:
            continue
        if filtro_ticker != "Todos" and op.ativo.codigo != filtro_ticker:
            continue
        filtered.append(op)

    st.dataframe(_operation_table(filtered), use_container_width=True, hide_index=True)
    st.caption(f"{len(filtered)} operação(ões) encontrada(s). Selecione uma abaixo para editar.")

    operation_options = {op.id: op for op in filtered}
    if not operation_options:
        return

    selected_id = st.selectbox(
        "Operação para editar",
        list(operation_options.keys()),
        format_func=lambda op_id: (
            f"#{op_id} | {operation_options[op_id].data_operacao.strftime('%d/%m/%Y')} | "
            f"{operation_options[op_id].tipo} | {operation_options[op_id].ativo.codigo} | "
            f"Qtd. {operation_options[op_id].quantidade}"
        ),
        key="select_aporte_edicao",
    )

    selected = get_operation(int(st.session_state.user_id), int(selected_id))
    if selected is None:
        st.error("A operação selecionada não foi encontrada.")
        return

    with st.container(border=True):
        st.markdown(f"### Editando operação #{selected.id}")
        st.caption("As alterações continuam vinculadas exclusivamente ao usuário logado.")
        submitted, payload = _render_operation_form(form_key=f"editar_operacao_{selected.id}", title="Editar operação", initial=selected)
        if submitted:
            ok, message = update_operation(
                usuario_id=int(st.session_state.user_id),
                operation_id=int(selected.id),
                **payload,
            )
            (st.success if ok else st.error)(message)
            if ok:
                st.rerun()


        st.divider()
        st.markdown("### Exclusão segura")
        st.warning("Excluir uma operação altera os cálculos futuros da carteira. Essa ação não pode ser desfeita pela tela de aportes.")
        with st.form(f"exclusao_segura_form_{selected.id}"):
            confirmar = st.checkbox(
                "Confirmo que desejo excluir permanentemente esta operação.",
                key=f"confirmar_exclusao_{selected.id}",
            )
            excluir = st.form_submit_button(
                "Excluir operação",
                key=f"btn_excluir_operacao_{selected.id}",
                type="secondary",
                use_container_width=True,
            )
        if excluir:
            if not confirmar:
                st.error("Marque a confirmação antes de excluir a operação.")
            else:
                ok, message = delete_operation(
                    usuario_id=int(st.session_state.user_id),
                    operation_id=int(selected.id),
                )
                (st.success if ok else st.error)(message)
                if ok:
                    st.session_state.pop("select_aporte_edicao", None)
                    st.rerun()

        with st.expander("Histórico desta operação", expanded=False):
            audits = list_operation_audit(int(st.session_state.user_id), int(selected.id))
            if not audits:
                st.info("Nenhum evento de auditoria para esta operação.")
            for audit in audits:
                label = {
                    "CRIACAO": "Criação",
                    "ALTERACAO": "Alteração",
                    "EXCLUSAO": "Exclusão",
                }.get(audit.acao, audit.acao)
                st.markdown(f"**{label}** — {audit.criado_em.strftime('%d/%m/%Y %H:%M:%S')} — registro #{audit.id}")
                left, right = st.columns(2)
                with left:
                    if audit.dados_antes:
                        st.json(audit.dados_antes)
                with right:
                    if audit.dados_depois:
                        st.json(audit.dados_depois)

    with st.expander("Auditoria geral das operações", expanded=False):
        history = list_audit_history(int(st.session_state.user_id), limit=200)
        if not history:
            st.info("Nenhum evento de auditoria registrado ainda.")
        else:
            data = []
            for audit in history:
                data.append({
                    "Registro": audit.id,
                    "Operação": f"#{audit.operacao_id}" if audit.operacao_id else "-",
                    "Ação": {"CRIACAO":"Criação", "ALTERACAO":"Alteração", "EXCLUSAO":"Exclusão"}.get(audit.acao, audit.acao),
                    "Data/hora": audit.criado_em.strftime('%d/%m/%Y %H:%M:%S'),
                })
            st.dataframe(pd.DataFrame(data), use_container_width=True, hide_index=True)


def render_aportes() -> None:
    st.title("Aportes")
    st.caption("Cadastre, consulte e edite compras e vendas. Todas as operações ficam vinculadas ao usuario_id da conta logada.")

    tab_new, tab_manage = st.tabs(["➕ Novo aporte", "📋 Ver e editar aportes"])
    with tab_new:
        with st.container(border=True):
            _render_nova_operacao()

    with tab_manage:
        with st.container(border=True):
            _render_consultar_editar()
