import re

import streamlit as st

from auth.security import validate_password
from auth.service import register_user
from utils.cpf import is_valid_cpf, normalize_cpf


def render_register() -> None:
    st.subheader("Criar conta")
    st.caption("O CPF identifica sua carteira personalizada. Seus investimentos ficarão vinculados ao usuario_id da conta.")

    with st.form("cadastro_form", clear_on_submit=False):
        nome = st.text_input("Nome completo")
        cpf = st.text_input("CPF", placeholder="000.000.000-00", max_chars=14)
        email = st.text_input("E-mail", placeholder="seu@email.com")
        senha = st.text_input("Senha", type="password", help="Mínimo de 8 caracteres, com maiúscula, minúscula e número.")
        confirmar = st.text_input("Confirmar senha", type="password")
        submitted = st.form_submit_button("Criar conta", key="btn_register_submit", use_container_width=True, type="primary")

    if not submitted:
        return

    cpf_digits = normalize_cpf(cpf)
    if len(nome.strip()) < 3:
        st.error("Informe o nome completo.")
        return
    if not is_valid_cpf(cpf_digits):
        st.error("CPF inválido.")
        return
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email.strip()):
        st.error("Informe um e-mail válido.")
        return
    valid, message = validate_password(senha)
    if not valid:
        st.error(message)
        return
    if senha != confirmar:
        st.error("As senhas não coincidem.")
        return

    ok, message = register_user(nome, cpf_digits, email, senha)
    if ok:
        st.success(message)
        st.session_state.view = "login"
        st.rerun()
    else:
        st.error(message)
