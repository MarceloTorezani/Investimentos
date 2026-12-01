import os
import smtplib
from email.message import EmailMessage
from urllib.parse import quote

from dotenv import load_dotenv

load_dotenv()


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Variável de ambiente {name} não configurada.")
    return value


def send_password_reset_email(recipient: str, token: str) -> None:
    host = _required("SMTP_HOST")
    user = _required("SMTP_USER")
    password = _required("SMTP_PASSWORD")
    from_email = os.getenv("SMTP_FROM", user)
    port = int(os.getenv("SMTP_PORT", "465"))
    use_ssl = os.getenv("SMTP_USE_SSL", "true").strip().lower() == "true"
    app_url = _required("APP_URL").rstrip("/")

    reset_url = f"{app_url}/?reset_token={quote(token)}"

    message = EmailMessage()
    message["Subject"] = "Recuperação de senha - Controle de Investimentos"
    message["From"] = from_email
    message["To"] = recipient
    message.set_content(
        "Olá!\n\n"
        "Recebemos uma solicitação para redefinir a senha da sua conta.\n\n"
        f"Acesse o link abaixo para criar uma nova senha:\n{reset_url}\n\n"
        "Este link expira em 30 minutos e só pode ser utilizado uma vez.\n\n"
        "Caso você não tenha solicitado a alteração, ignore este e-mail.\n"
    )

    if use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=15) as smtp:
            smtp.login(user, password)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=15) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(message)
