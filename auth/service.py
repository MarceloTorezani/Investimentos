from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from auth.security import generate_reset_token, hash_password, hash_reset_token, verify_password
from config.database import get_session
from database.models import PasswordReset, Usuario
from utils.cpf import normalize_cpf


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def register_user(nome: str, cpf: str, email: str, password: str) -> tuple[bool, str]:
    cpf = normalize_cpf(cpf)
    email = email.strip().lower()
    nome = nome.strip()

    with get_session() as db:
        existing = db.scalar(
            select(Usuario).where(or_(Usuario.cpf == cpf, Usuario.email == email))
        )
        if existing:
            if existing.cpf == cpf:
                return False, "Já existe um usuário cadastrado com este CPF."
            return False, "Já existe um usuário cadastrado com este e-mail."

        user = Usuario(
            nome=nome,
            cpf=cpf,
            email=email,
            senha_hash=hash_password(password),
        )
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return False, "Não foi possível concluir o cadastro. CPF ou e-mail já utilizado."
        return True, "Cadastro realizado com sucesso."


def authenticate(identifier: str, password: str) -> Usuario | None:
    identifier = identifier.strip().lower()
    cpf = normalize_cpf(identifier)
    with get_session() as db:
        user = db.scalar(
            select(Usuario).where(or_(Usuario.email == identifier, Usuario.cpf == cpf))
        )
        if not user or not user.ativo or not verify_password(password, user.senha_hash):
            return None
        return user


def get_user_by_id(user_id: int) -> Usuario | None:
    with get_session() as db:
        return db.get(Usuario, user_id)


def update_password(user_id: int, new_password: str) -> bool:
    with get_session() as db:
        user = db.get(Usuario, user_id)
        if not user:
            return False
        user.senha_hash = hash_password(new_password)
        db.execute(
            update(PasswordReset)
            .where(PasswordReset.usuario_id == user_id, PasswordReset.usado_em.is_(None))
            .values(usado_em=_utcnow_naive())
        )
        db.commit()
        return True


def update_profile(user_id: int, nome: str, email: str) -> tuple[bool, str]:
    nome = nome.strip()
    email = email.strip().lower()
    with get_session() as db:
        user = db.get(Usuario, user_id)
        if not user:
            return False, "Usuário não encontrado."

        duplicate = db.scalar(
            select(Usuario).where(Usuario.email == email, Usuario.id != user_id)
        )
        if duplicate:
            return False, "Este e-mail já está cadastrado em outra conta."

        user.nome = nome
        user.email = email
        db.commit()
        return True, "Dados atualizados com sucesso."


def change_password_authenticated(user_id: int, current_password: str, new_password: str) -> tuple[bool, str]:
    with get_session() as db:
        user = db.get(Usuario, user_id)
        if not user:
            return False, "Usuário não encontrado."
        if not verify_password(current_password, user.senha_hash):
            return False, "A senha atual está incorreta."
        user.senha_hash = hash_password(new_password)
        db.commit()
        return True, "Senha alterada com sucesso."


def create_password_reset(user_email: str, expires_minutes: int = 30) -> tuple[str | None, str | None]:
    email = user_email.strip().lower()
    with get_session() as db:
        user = db.scalar(select(Usuario).where(Usuario.email == email, Usuario.ativo.is_(True)))
        if not user:
            return None, None

        db.execute(
            update(PasswordReset)
            .where(PasswordReset.usuario_id == user.id, PasswordReset.usado_em.is_(None))
            .values(usado_em=_utcnow_naive())
        )

        raw, digest = generate_reset_token()
        reset = PasswordReset(
            usuario_id=user.id,
            token_hash=digest,
            expira_em=_utcnow_naive() + timedelta(minutes=expires_minutes),
        )
        db.add(reset)
        db.commit()
        return raw, user.email


def get_valid_reset(reset_token: str) -> PasswordReset | None:
    digest = hash_reset_token(reset_token)
    with get_session() as db:
        reset = db.scalar(
            select(PasswordReset).where(
                PasswordReset.token_hash == digest,
                PasswordReset.usado_em.is_(None),
                PasswordReset.expira_em > _utcnow_naive(),
            )
        )
        return reset


def consume_password_reset(reset_token: str, new_password: str) -> tuple[bool, str]:
    digest = hash_reset_token(reset_token)
    with get_session() as db:
        reset = db.scalar(
            select(PasswordReset).where(
                PasswordReset.token_hash == digest,
                PasswordReset.usado_em.is_(None),
                PasswordReset.expira_em > _utcnow_naive(),
            )
        )
        if not reset:
            return False, "O link de recuperação é inválido ou expirou."

        user = db.get(Usuario, reset.usuario_id)
        if not user or not user.ativo:
            return False, "Não foi possível concluir a recuperação da senha."

        user.senha_hash = hash_password(new_password)
        reset.usado_em = _utcnow_naive()
        db.commit()
        return True, "Senha redefinida com sucesso."
