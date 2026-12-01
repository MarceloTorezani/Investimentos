import streamlit as st
import os

from auth.service import change_password_authenticated, update_profile
from config.database import test_connection
from services.portfolio_service import calculate_portfolio
from utils.cpf import format_cpf


def render_home() -> None:
    st.markdown(f"# Olá, {st.session_state.user_name.split()[0]} 👋")
    st.caption("Seu centro de controle de investimentos")
    BRAPI_TOKEN = os.getenv("BRAPI_API_KEY", "").strip()
    st.caption(BRAPI_TOKEN)

    try:
        portfolio = calculate_portfolio(int(st.session_state.user_id))
        def brl(v):
            if v is None:
                return "-"
            return f"R$ {float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        def pct(v):
            return f"{float(v or 0):,.2f}%".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        portfolio = None
        brl = lambda v: "-"
        pct = lambda v: "-"

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Patrimônio total", brl(portfolio["patrimonio_brl"]) if portfolio else "-")
    c2.metric("Custo das posições", brl(portfolio["total_custo_brl"]) if portfolio else "-")
    c3.metric("Resultado total", brl(portfolio["resultado_total_brl"]) if portfolio else "-")
    c4.metric("Rentabilidade", pct(portfolio["rentabilidade_total_pct"]) if portfolio else "-")
    if portfolio:
        st.caption(f"Caixa: {brl(portfolio['saldo_caixa_brl'])} | US$ {float(portfolio['saldo_caixa_usd']):,.2f}".replace(",", "X").replace(".", ",").replace("X", "."))

    st.divider()
    st.subheader("Carteira")
    st.info("O patrimônio inclui posições e caixa em BRL/USD, com cotações atuais disponíveis.")

    a, b, c = st.columns(3)
    with a:
        st.markdown("### Ações / FIIs")
        st.write("Cadastro de ativos, compras, vendas e preço médio.")
    with b:
        st.markdown("### Renda fixa")
        st.write("CDB, LCI, LCA, CRI, CRA e debêntures.")
    with c:
        st.markdown("### Internacional")
        st.write("Stocks, ETFs internacionais e BDRs, incluindo efeito cambial.")


def render_profile() -> None:
    st.subheader("Meu perfil")
    st.caption("Atualize seus dados de acesso. O CPF é somente leitura nesta etapa.")

    with st.form("profile_form", clear_on_submit=False):
        name = st.text_input("Nome completo", value=st.session_state.get("user_name", ""))
        current_email = st.session_state.get("user_email", "")
        email = st.text_input("E-mail", value=current_email)
        cpf = st.text_input("CPF", value=format_cpf(st.session_state.get("user_cpf", "")), disabled=True)
        submitted = st.form_submit_button("Salvar dados", key="btn_save_profile", type="primary", use_container_width=True)

    if submitted:
        ok, message = update_profile(st.session_state.user_id, name, email)
        if ok:
            st.session_state.user_name = name.strip()
            st.session_state.user_email = email.strip().lower()
            st.success(message)
        else:
            st.error(message)

    st.divider()
    st.subheader("Alterar senha")
    with st.form("change_password_form", clear_on_submit=False):
        current = st.text_input("Senha atual", type="password")
        new = st.text_input("Nova senha", type="password")
        confirm = st.text_input("Confirmar nova senha", type="password")
        submitted = st.form_submit_button("Alterar senha", key="btn_change_password", use_container_width=True)

    if submitted:
        if new != confirm:
            st.error("As senhas não coincidem.")
            return
        from auth.security import validate_password
        valid, message = validate_password(new)
        if not valid:
            st.error(message)
            return
        ok, message = change_password_authenticated(st.session_state.user_id, current, new)
        if ok:
            st.success(message)
        else:
            st.error(message)


def render_system_status() -> None:
    st.subheader("Status do sistema")
    try:
        test_connection()
        st.success("Banco de dados conectado e respondendo.")
    except Exception as exc:
        st.error("Banco de dados indisponível.")
        st.caption(str(exc))
