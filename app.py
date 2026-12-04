import streamlit as st

from auth.service import get_user_by_id
from config.database import init_db, test_connection
from pages.aportes import render_aportes
from pages.acoes_corporativas import render_corporate_actions
from pages.auditoria import render_auditoria
from pages.caixa import render_caixa
from pages.carteira import render_carteira
from pages.proventos import render_proventos
from pages.relatorios import render_relatorios
from pages.renda_fixa import render_renda_fixa
from pages.home import render_home, render_profile, render_system_status
from pages.login import render_forgot_password, render_login
from pages.register import render_register
from utils.ui import apply_theme, render_brand_header

st.set_page_config(
    page_title="Minha Carteira | Controle de Investimentos",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

apply_theme()


def init_session() -> None:
    defaults = {
        "authenticated": False,
        "user_id": None,
        "user_name": "",
        "user_email": "",
        "user_cpf": "",
        "is_admin": False,
        "view": "login",
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def do_login(user_id: int) -> None:
    user = get_user_by_id(user_id)
    if not user or not user.ativo:
        st.session_state.clear()
        st.rerun()
    st.session_state.authenticated = True
    st.session_state.user_id = user.id
    st.session_state.user_name = user.nome
    st.session_state.user_email = user.email
    st.session_state.user_cpf = user.cpf
    st.session_state.is_admin = bool(user.eh_admin)
    st.session_state.view = "home"


def render_authenticated_shell() -> None:
    with st.sidebar:
        st.markdown("# 📊 Minha Carteira")
        st.caption(st.session_state.user_name)
        st.divider()

        options = {
            "home": "Dashboard",
            "profile": "Meu perfil",
            "status": "Status do sistema",
            "aportes": "Aportes",
            "carteira": "Carteira",
            "auditoria": "Auditoria da carteira",
            "relatorios": "Relatórios",
            "proventos": "Proventos",
            "caixa": "Fluxos de caixa",
            "renda_fixa": "Renda fixa",
            "acoes_corporativas": "Desdobramentos e bonificações",
        }
        for key, label in options.items():
            if st.button(label, key=f"nav_{key}", use_container_width=True, type="secondary" if st.session_state.view != key else "primary"):
                st.session_state.view = key
                st.rerun()

        st.divider()
        st.caption("Módulos de investimentos")
        if st.button("Aportes", key="nav_aportes_module", use_container_width=True, type="secondary" if st.session_state.view != "aportes" else "primary"):
            st.session_state.view = "aportes"
            st.rerun()
        if st.button("Fluxos de caixa", key="nav_caixa_module", use_container_width=True, type="secondary" if st.session_state.view != "caixa" else "primary"):
            st.session_state.view = "caixa"
            st.rerun()
        if st.button("Renda fixa", key="nav_renda_fixa_module", use_container_width=True, type="secondary" if st.session_state.view != "renda_fixa" else "primary"):
            st.session_state.view = "renda_fixa"
            st.rerun()
        if st.button("Desdobramentos e bonificações", key="nav_corporate_actions_module", use_container_width=True, type="secondary" if st.session_state.view != "acoes_corporativas" else "primary"):
            st.session_state.view = "acoes_corporativas"
            st.rerun()
        st.divider()
        if st.button("Sair", key="btn_logout_sidebar", use_container_width=True):
            st.session_state.clear()
            st.rerun()

    if st.session_state.view == "aportes":
        render_aportes()
    elif st.session_state.view == "carteira":
        render_carteira()
    elif st.session_state.view == "auditoria":
        render_auditoria()
    elif st.session_state.view == "relatorios":
        render_relatorios()
    elif st.session_state.view == "proventos":
        render_proventos()
    elif st.session_state.view == "caixa":
        render_caixa()
    elif st.session_state.view == "renda_fixa":
        render_renda_fixa()
    elif st.session_state.view == "acoes_corporativas":
        render_corporate_actions()
    elif st.session_state.view == "profile":
        render_profile()
    elif st.session_state.view == "status":
        render_system_status()
    else:
        render_home()


def render_public_shell() -> None:
    left, right = st.columns([1.1, 0.9], gap="large")
    with left:
        render_brand_header(
            "Controle de Investimentos",
            "Uma visão única para renda fixa, ações, FIIs, BDRs e stocks.",
        )
        st.markdown("### Sua carteira, organizada por CPF")
        st.write("Cadastre seus investimentos, acompanhe o patrimônio e evolua para uma análise completa de rentabilidade.")
        st.write("🔒 Senhas protegidas • 👤 Carteira individual • 🗄️ MySQL")
    with right:
        st.markdown('<div class="auth-panel">', unsafe_allow_html=True)
        if st.session_state.view == "register":
            render_register()
            if st.button("Já tenho uma conta", key="btn_go_login_from_register", use_container_width=True):
                st.session_state.view = "login"
                st.rerun()
        elif st.session_state.view == "forgot_password":
            render_forgot_password()
        else:
            render_login()
        st.markdown('</div>', unsafe_allow_html=True)


def main() -> None:
    init_session()

    try:
        init_db()
        test_connection()
    except Exception as exc:
        st.error("Não foi possível inicializar a aplicação.")
        st.code(str(exc))
        st.info("Confira o arquivo .env e os dados do MySQL da Hostinger.")
        st.stop()

    if st.session_state.authenticated:
        render_authenticated_shell()
    else:
        render_public_shell()


if __name__ == "__main__":
    main()
