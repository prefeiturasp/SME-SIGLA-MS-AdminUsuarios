"""DRF views for the usuarios module."""

from __future__ import annotations

import logging
from typing import Any

from django.contrib.auth.tokens import default_token_generator
from django.utils.http import urlsafe_base64_decode
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView

from usuarios.api.schemas import (
    OPERACOES_ALTERAR_EMAIL,
    OPERACOES_ALTERAR_SENHA,
    OPERACOES_BUSCAR_USUARIO_EOL,
    OPERACOES_CRIAR_USUARIO,
    OPERACOES_ESQUECI_SENHA,
    OPERACOES_LOGIN,
    OPERACOES_MEUS_DADOS,
    OPERACOES_NOVA_SENHA,
    TAG_AUTENTICACAO,
    TAG_MINHA_CONTA,
    TAG_USUARIOS,
)
from usuarios.exceptions import (
    AutenticacaoCredenciaisInvalidasError,
    AutenticacaoRequisicaoError,
    AutenticacaoRespostaInvalidaError,
    AutenticacaoUpstreamError,
    SmeIntegracaoException,
)
from usuarios.repository import UserRepository
from usuarios.serializers import (
    AlterarEmailSerializer,
    AlterarSenhaSerializer,
    BuscarUsuarioEolSerializer,
    CreateUserSerializer,
    CriarNovaSenhaSerializer,
    EsqueciSenhaSerializer,
    LoginSerializer,
)
from usuarios.services.autenticacao import AutenticacaoService
from usuarios.services.email import EmailService
from usuarios.services.sme_integracao import SmeIntegracaoService

logger = logging.getLogger(__name__)


def _mask_email(email: str) -> str:
    """Mask email.

    Args:
        email: Endereço de e-mail a ser atualizado.

    Returns:
        Conteúdo textual gerado.
    """
    try:
        local, domain = email.split("@", 1)
    except ValueError:
        return "***"
    if not local:
        return f"***@{domain}"
    if len(local) <= 2:
        masked_local = local[0] + "*" * max(1, len(local) - 1)
    else:
        masked_local = local[0] + "*" * (len(local) - 2) + local[-1]
    return f"{masked_local}@{domain}"


@extend_schema(tags=[TAG_AUTENTICACAO])
@extend_schema_view(**OPERACOES_LOGIN)
class LoginView(TokenObtainPairView):
    """Representa LoginView."""

    permission_classes = [permissions.AllowAny]  # type: ignore[assignment]
    authentication_classes: list = []  # type: ignore[assignment]

    def post(self, request: Any) -> Any:
        """Autentica o usuário e retorna os dados de acesso."""
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        logger.info(
            f"Autenticando usuario: {serializer.validated_data['usuario']}"
            f"senha: {serializer.validated_data['senha'][0]}***"
        )
        user = UserRepository.obter_por_username(
            serializer.validated_data["usuario"]
        )
        logger.info(f"Usuario: {user}")
        if not user:
            logger.info("Usuário não encontrado")
            return Response(
                {"detail": "Usuário não encontrado"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        try:
            data = AutenticacaoService.autentica(
                serializer.validated_data["usuario"],
                serializer.validated_data["senha"],
            )
        except AutenticacaoCredenciaisInvalidasError:
            logger.info("Credenciais inválidas")
            return Response(
                {"detail": "Credenciais inválidas"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        except (
            AutenticacaoRespostaInvalidaError,
            AutenticacaoUpstreamError,
            AutenticacaoRequisicaoError,
        ) as exc:
            logger.exception(f"Falha no serviço de autenticação: {str(exc)}")
            return Response(
                {"detail": "Falha no serviço de autenticação"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        logger.info("Autenticado com sucesso")
        AutenticacaoService.atualizar_usuario_com_dados_autenticacao(
            user=user, dados=data, senha=serializer.validated_data["senha"]
        )
        response_data = AutenticacaoService.montar_resposta_login(
            data, user
        )
        return Response(response_data, status=status.HTTP_200_OK)


@extend_schema(tags=[TAG_AUTENTICACAO])
@extend_schema_view(**OPERACOES_ESQUECI_SENHA)
class EsqueciSenhaView(APIView):
    """Representa EsqueciSenhaView."""

    permission_classes = [permissions.AllowAny]
    authentication_classes: list = []

    def post(self, request: Any) -> Any:
        """Solicita envio de e-mail para recuperação de senha."""
        serializer = EsqueciSenhaSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        rf = serializer.validated_data.get("rf")
        email = serializer.validated_data.get("email")
        logger.info(
            f"Solicitando envio de e-mail para recuperação de "
            f"senha | rf={rf} | email={email}"
        )
        if rf:
            user = UserRepository.obter_por_username(rf)
        else:
            user = UserRepository.obter_por_email(email)
        if not user:
            logger.info(f"Usuário não encontrado")
            return Response(
                {"detail": "Usuário não encontrado"},
                status=status.HTTP_404_NOT_FOUND,
            )
        try:
            info = SmeIntegracaoService.informacao_usuario(user.username)
        except Exception as exc:
            logger.exception(f"Falha ao consultar dados do usuário: {str(exc)}")
            return Response(
                {"detail": "Falha ao consultar dados do usuário"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        email = (info or {}).get("Email") or (info or {}).get("email")
        nome = (
            (info or {}).get("Nome")
            or (info or {}).get("nome")
            or user.first_name
        )
        if not email:
            logger.info("E-mail não encontrado para o usuário")
            return Response(
                {"detail": "E-mail não encontrado para o usuário"},
                status=status.HTTP_404_NOT_FOUND,
            )
        try:
            EmailService.enviar_email_esqueci_senha(
                user=user, email=email, nome=nome
            )
        except Exception as exc:
            logger.exception(f"Falha ao enviar e-mail: {str(exc)}")
            return Response(
                {"detail": "Falha ao enviar e-mail"},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(
            {
                "usuario": user.username,
                "email": _mask_email(email),
                "email_enviado": True,
            },
            status=status.HTTP_200_OK,
        )


@extend_schema(tags=[TAG_AUTENTICACAO])
@extend_schema_view(**OPERACOES_NOVA_SENHA)
class CriarNovaSenhaView(APIView):
    """Representa CriarNovaSenhaView."""

    permission_classes = [permissions.AllowAny]
    authentication_classes: list = []

    def post(self, request: Any) -> Any:
        """Redefine a senha com base no token de recuperação."""
        serializer = CriarNovaSenhaSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uidb64 = serializer.validated_data["uid"]
        token = serializer.validated_data["token"]
        nova_senha = serializer.validated_data["nova_senha"]
        logger.info(
            f"Redefinindo senha | uid={uidb64[0]}*** | token={token[0]}*** | "
            f"nova_senha={nova_senha[0]}***"
        )
        try:
            uid = urlsafe_base64_decode(uidb64).decode()
            user = UserRepository.obter_por_pk(uid)
        except Exception as exc:
            logger.exception(f"UID inválido: {str(exc)}")
            return Response(
                {"detail": "UID inválido"}, status=status.HTTP_400_BAD_REQUEST
            )
        if not default_token_generator.check_token(user, token):
            logger.info("Token inválido")
            return Response(
                {"detail": "Token inválido"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            SmeIntegracaoService.redefine_senha(user.username, nova_senha)
        except SmeIntegracaoException as e:
            logger.error(f"Falha ao redefinir senha no SME Integração: {e}")
            return Response(
                {"detail": "Falha ao redefinir senha no SME Integração"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        user.set_password(nova_senha)
        UserRepository.salvar(user, campos_atualizacao=["password"])
        return Response(
            {"detail": "Senha alterada com sucesso"}, status=status.HTTP_200_OK
        )


@extend_schema(tags=[TAG_MINHA_CONTA])
@extend_schema_view(**OPERACOES_MEUS_DADOS)
class MeusDadosView(APIView):
    """Representa MeusDadosView."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request: Any) -> Any:
        """Retorna perfil e dados do usuário autenticado."""
        user = request.user
        nome_completo = f"{user.first_name} {user.last_name}".strip()
        grupos = UserRepository.nomes_grupos_sem_ordem(user)
        logger.info(
            f"Retornando perfil e dados do usuário | rf={user.username} | "
            f"nome_completo={nome_completo} | email={user.email} | "
            f"grupos={grupos}"
        )
        return Response(
            {
                "rf": user.username,
                "nome_completo": nome_completo,
                "email": user.email,
                "perfil_acesso": grupos,
            },
            status=status.HTTP_200_OK,
        )


@extend_schema(tags=[TAG_MINHA_CONTA])
@extend_schema_view(**OPERACOES_ALTERAR_SENHA)
class AlterarSenhaView(APIView):
    """Representa AlterarSenhaView."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Any) -> Any:
        """Altera a senha do usuário autenticado."""
        serializer = AlterarSenhaSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = request.user
        senha_atual = serializer.validated_data["senha_atual"]
        nova_senha = serializer.validated_data["nova_senha"]
        logger.info(
            f"Alterando senha | rf={user.username} | "
            f"senha_atual={senha_atual[0]}*** | "
            f"nova_senha={nova_senha[0]}***"
        )
        if not user.check_password(senha_atual):
            logger.info("Senha atual incorreta")
            return Response(
                {"detail": "Senha atual incorreta."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            SmeIntegracaoService.redefine_senha(user.username, nova_senha)
        except SmeIntegracaoException as e:
            logger.exception(f"Falha ao redefinir senha no SME Integração: {e}")
            return Response(
                {"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST
            )
        user.set_password(nova_senha)
        UserRepository.salvar(user, campos_atualizacao=["password"])
        logger.info("Senha alterada com sucesso")
        return Response(
            {"detail": "Senha alterada com sucesso"}, status=status.HTTP_200_OK
        )


@extend_schema(tags=[TAG_USUARIOS])
@extend_schema_view(**OPERACOES_BUSCAR_USUARIO_EOL)
class BuscarUsuarioEolView(APIView):
    """Representa BuscarUsuarioEolView."""

    permission_classes = [permissions.AllowAny]
    authentication_classes: list = []

    def post(self, request: Any) -> Any:
        """Consulta dados do servidor no EOL pelo RF informado."""
        serializer = BuscarUsuarioEolSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        rf = serializer.validated_data["rf"]
        logger.info(
            f"Consultando dados do usuário no EOL | rf={rf}"
        )
        if UserRepository.existe_por_username(rf):
            logger.info("Usuário já cadastrado no SIGLA")
            return Response(
                {"detail": "Usuário já cadastrado no SIGLA."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            info = SmeIntegracaoService.informacao_usuario(rf)
        except SmeIntegracaoException as exc:
            logger.exception(f"Falha ao consultar EOL | rf={rf} | erro={str(exc)}") # noqa: E501
            return Response(
                {"detail": "Usuário não encontrado no EOL."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            logger.exception(f"Falha ao consultar EOL para RF: {rf} | erro={str(exc)}") # noqa: E501
            return Response(
                {"detail": "Falha ao consultar o EOL."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        nome = (info or {}).get("Nome") or (info or {}).get("nome", "")
        email = (info or {}).get("Email") or (info or {}).get("email", "")
        if not nome and (not email):
            logger.info("Usuário não encontrado no EOL")
            return Response(
                {"detail": "Usuário não encontrado no EOL."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {"username": rf, "nome": nome, "email": email},
            status=status.HTTP_200_OK,
        )


@extend_schema(tags=[TAG_USUARIOS])
@extend_schema_view(**OPERACOES_CRIAR_USUARIO)
class CriarUsuarioView(APIView):
    """Representa CriarUsuarioView."""

    permission_classes = [permissions.AllowAny]
    authentication_classes: list = []

    def post(self, request: Any) -> Any:
        """Cadastra um novo usuário no SIGLA."""
        serializer = CreateUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        username = serializer.validated_data["username"]
        email = serializer.validated_data["email"]
        nome = serializer.validated_data["nome"]
        logger.info(
            f"Cadastrando novo usuário | username={username} | "
            f"email={email} | nome={nome}"
        )
        if UserRepository.existe_por_username(username):
            logger.info("Nome de usuário já está cadastrado")
            return Response(
                {"detail": "Nome de usuário já está cadastrado."},
                status=status.HTTP_409_CONFLICT,
            )
        if UserRepository.existe_por_email(email):
            logger.info("E-mail já está cadastrado")
            return Response(
                {"detail": "E-mail já está cadastrado."},
                status=status.HTTP_409_CONFLICT,
            )
        partes = nome.strip().split(" ", 1)
        first_name = partes[0]
        last_name = partes[1] if len(partes) > 1 else ""
        user = UserRepository.criar(
            username=username,
            email=email,
            first_name=first_name,
            last_name=last_name,
        )
        return Response(
            {"detail": "Usuário criado com sucesso", "user": user.username},
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=[TAG_MINHA_CONTA])
@extend_schema_view(**OPERACOES_ALTERAR_EMAIL)
class AlterarEmailView(APIView):
    """Representa AlterarEmailView."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Any) -> Any:
        """Atualiza o e-mail do usuário autenticado."""
        serializer = AlterarEmailSerializer(
            data=request.data, context={"user": request.user}
        )
        serializer.is_valid(raise_exception=True)
        user = request.user
        novo_email = serializer.validated_data["novo_email"]
        logger.info(
            f"Alterando e-mail | rf={user.username} | novo_email={novo_email}"
        )
        try:
            SmeIntegracaoService.alterar_email(user.username, novo_email)
        except SmeIntegracaoException as e:
            logger.exception(f"Falha ao alterar email no SME Integração: {e}")
            return Response(
                {"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST
            )
        user.email = novo_email
        UserRepository.salvar(user, campos_atualizacao=["email"])
        logger.info("E-mail alterado com sucesso")
        return Response(
            {"detail": "Email alterado com sucesso"}, status=status.HTTP_200_OK
        )
