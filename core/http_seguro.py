"""Helper compartilhado de proteção contra SSRF com resolução DNS única e IP pinning."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

import requests
import urllib3

_HOSTS_PROIBIDOS = frozenset({"localhost", "metadata.google.internal"})


def _parece_ip(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        return False
    return True


def _ip_proibido(texto: str) -> bool:
    try:
        endereco = ipaddress.ip_address(texto.split("%", 1)[0])
    except ValueError:
        return True
    mapeado = getattr(endereco, "ipv4_mapped", None)
    if mapeado is not None:
        endereco = mapeado
    return (
        not endereco.is_global
        or endereco.is_private
        or endereco.is_loopback
        or endereco.is_link_local
        or endereco.is_reserved
        or endereco.is_multicast
        or endereco.is_unspecified
    )


def resolver_publico(hostname: str) -> list[str] | None:
    """Resolve uma vez via DNS. Recusa o host se qualquer IP retornado não for público."""
    nome = hostname.strip().strip(".").lower()
    if not nome or nome in _HOSTS_PROIBIDOS or nome.endswith(".local"):
        return None
    if _parece_ip(nome):
        literal = nome.split("%", 1)[0]
        if _ip_proibido(literal):
            return None
        return [literal]
    try:
        enderecos = socket.getaddrinfo(nome, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return None
    ips: list[str] = []
    for item in enderecos:
        ip = item[4][0]
        if _ip_proibido(ip):
            return None
        if ip not in ips:
            ips.append(ip)
    if not ips:
        return None
    return ips


def host_publico(hostname: str) -> bool:
    """Indica se o hostname resolve exclusivamente para endereços públicos."""
    return resolver_publico(hostname) is not None


def _conexao_no_ip(ip: str, base: type) -> type:
    class ConexaoNoIp(base):
        def _new_conn(self):  # type: ignore[no-untyped-def]
            nome = self._dns_host
            self._dns_host = ip
            try:
                return super()._new_conn()
            finally:
                self._dns_host = nome

    return ConexaoNoIp


class _GerenteIpFixo(urllib3.PoolManager):
    def __init__(self, ip: str, nome: str, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._ip = ip
        self._nome = nome

    def _new_pool(self, scheme, host, port, request_context=None):  # type: ignore[no-untyped-def]
        contexto = dict(request_context) if request_context is not None else None
        if scheme == "https":
            if contexto is None:
                contexto = dict(self.connection_pool_kw)
            contexto["server_hostname"] = self._nome
            contexto["assert_hostname"] = self._nome
        pool = super()._new_pool(scheme, host, port, request_context=contexto)
        pool.ConnectionCls = _conexao_no_ip(self._ip, pool.ConnectionCls)
        return pool


class _AdaptadorIpFixo(requests.adapters.HTTPAdapter):
    def __init__(self, ip: str, nome: str) -> None:
        self._ip = ip
        self._nome = nome
        super().__init__()

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):  # type: ignore[no-untyped-def]
        self._pool_connections = connections
        self._pool_maxsize = maxsize
        self._pool_block = block
        self.poolmanager = _GerenteIpFixo(
            self._ip,
            self._nome,
            num_pools=connections,
            maxsize=maxsize,
            block=block,
            **pool_kwargs,
        )


def mapa_resolve(hostname: str, url: str, ip: str) -> dict[str, str]:
    """Monta o mapeamento HOST:PORT -> IP exigido pelo CurlOpt.RESOLVE da libcurl."""
    partes = urlsplit(url)
    if partes.port:
        porta = partes.port
    elif partes.scheme == "https":
        porta = 443
    else:
        porta = 80
    return {f"{hostname}:{porta}": ip}


def abrir_requisicao_fixada(
    url: str,
    hostname: str,
    ip: str,
    *,
    timeout: float | tuple[float, float] = (3, 5),
    headers: dict[str, str] | None = None,
    stream: bool = True,
    somente_https: bool = False,
    method: str = "GET",
    data: dict[str, str] | None = None,
) -> requests.Response:
    """Abre conexão HTTP(S) no IP já validado preservando SNI, TLS (verify=True) e Host."""
    partes = urlsplit(url)
    esquemas_permitidos = {"https"} if somente_https else {"http", "https"}
    if partes.scheme not in esquemas_permitidos or not partes.hostname:
        raise ValueError("URL inválida ou esquema não permitido.")
    if _ip_proibido(ip):
        raise ValueError("Endereço IP não público recusado.")
    verbo = method.strip().upper()
    if verbo not in {"GET", "POST", "HEAD"}:
        raise ValueError("Método HTTP não permitido.")

    sessao = requests.Session()
    sessao.trust_env = False
    adaptador = _AdaptadorIpFixo(ip, hostname)
    sessao.mount("https://", adaptador)
    if not somente_https:
        sessao.mount("http://", adaptador)
    try:
        resposta = sessao.request(
            verbo,
            url,
            allow_redirects=False,
            timeout=timeout,
            stream=stream,
            verify=True,
            headers=headers,
            data=data,
        )
    except Exception:
        sessao.close()
        raise

    fechar_resposta = resposta.close

    def fechar() -> None:
        try:
            fechar_resposta()
        finally:
            sessao.close()

    resposta.close = fechar  # type: ignore[method-assign]
    return resposta
