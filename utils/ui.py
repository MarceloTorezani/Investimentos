import streamlit as st


def apply_theme() -> None:
    st.markdown(
        """
        <style>
        :root { --brand: #0f766e; --brand-dark: #115e59; }
        .block-container { max-width: 1280px; padding-top: 2rem; padding-bottom: 2rem; }
        [data-testid="stSidebar"] { border-right: 1px solid rgba(128,128,128,.18); }
        .brand-card {
            padding: 1.4rem 1.5rem;
            border: 1px solid rgba(128,128,128,.18);
            border-radius: 18px;
            background: linear-gradient(135deg, rgba(15,118,110,.10), rgba(15,118,110,.02));
            margin-bottom: 1rem;
        }
        .brand-title { font-size: 2rem; font-weight: 700; margin: 0; }
        .brand-subtitle { color: #667085; margin-top: .35rem; }
        .auth-panel {
            max-width: 520px; margin: 0 auto; padding: 2rem;
            border: 1px solid rgba(128,128,128,.18); border-radius: 18px;
        }
        .section-note { color: #667085; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_brand_header(title: str, subtitle: str) -> None:
    st.markdown(
        f'<div class="brand-card"><div class="brand-title">{title}</div><div class="brand-subtitle">{subtitle}</div></div>',
        unsafe_allow_html=True,
    )
