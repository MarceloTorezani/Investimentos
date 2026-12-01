import streamlit as st

from auth.security import validate_password
from auth.service import (
    authenticate,
    consume_password_reset,
    create_password_reset,
)
from services.email_service import send_password_reset_email


def _show_forgot_password() -> None:
    st.subheader("Recuperar senha")
    st.caption("Informe o e-mail cadastrado. Enviaremos um link para redefinição.")
    with st.form("forgot_password_form", clear_on_submit=False):
        email = st.text_input("E-mail", placeholder="seu@email.com")
        submitted = st.form_submit_button("Enviar link", key="btn_send_reset_link", use_container_width=True, type="primary")

    if submitted:
        if not email.strip():
            st.error("Informe seu e-mail.")
            return
        try:
            token, recipient = create_password_reset(email)
            # Resposta genérica para não revelar se o e-mail existe.
            if token and recipient:
                send_password_reset_email(recipient, token)
            st.success("Se houver uma conta com este e-mail, o link de recuperação será enviado.")
        except Exception:
            st.error("Não foi possível enviar o link agora. Verifique a configuração de e-mail do sistema.")


def _show_reset_password(token: str) -> None:
    st.subheader("Redefinir senha")
    st.caption("Escolha uma nova senha. O link expira em 30 minutos.")
    with st.form("reset_password_form", clear_on_submit=False):
        password = st.text_input("Nova senha", type="password")
        confirm = st.text_input("Confirmar nova senha", type="password")
        submitted = st.form_submit_button("Redefinir senha", key="btn_reset_password", use_container_width=True, type="primary")

    if submitted:
        valid, message = validate_password(password)
        if not valid:
            st.error(message)
            return
        if password != confirm:
            st.error("As senhas não coincidem.")
            return
        ok, message = consume_password_reset(token, password)
        if ok:
            st.success(message)
            st.query_params.clear()
            st.session_state.view = "login"
            st.rerun()
        else:
            st.error(message)


def render_login() -> None:
    reset_token = st.query_params.get("reset_token")
    if reset_token:
        _show_reset_password(reset_token)
        return

    st.subheader("Entrar")
    st.caption("Acesse sua carteira personalizada de investimentos.")

    with st.form("login_form", clear_on_submit=False):
        identifier = st.text_input("E-mail ou CPF", placeholder="seu@email.com ou 000.000.000-00")
        password = st.text_input("Senha", type="password")
        submitted = st.form_submit_button("Entrar", key="btn_login", use_container_width=True, type="primary")

    if submitted:
        user = authenticate(identifier, password)
        if user:
            st.session_state.authenticated = True
            st.session_state.user_id = user.id
            st.session_state.user_name = user.nome
            st.session_state.is_admin = user.eh_admin
            st.session_state.view = "home"
            st.rerun()
        else:
            st.error("E-mail/CPF ou senha inválidos.")

    col1, col2 = st.columns(2)
    with col1:
        if st.button("Criar minha conta", key="btn_create_account", use_container_width=True):
            st.session_state.view = "register"
            st.rerun()
    with col2:
        if st.button("Esqueci minha senha", key="btn_forgot_password", use_container_width=True):
            st.session_state.view = "forgot_password"
            st.rerun()


def render_forgot_password() -> None:
    _show_forgot_password()
    st.divider()
    if st.button("Voltar para o login", key="btn_back_login", use_container_width=True):
        st.session_state.view = "login"
        st.rerun()
