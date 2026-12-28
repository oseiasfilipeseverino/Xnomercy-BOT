"""Percurso de ponta a ponta: usa o bot inteiro como as pessoas usam no Discord.

Os outros testes olham um pedaço cada um. De 08/07 a 22/12/2026 o /preco respondeu "nenhum item
encontrado" para quem escolhia a sugestão da lista, com a bateria toda verde: a lista manda o
código do item, e a busca só era testada com o nome. Aqui as partes conversam entre si.

De verdade: o bot, a discord.py e o banco (um só deste teste). De mentira: o Discord, a API do
Albion e o site. A rede fica fechada.

O que faz: a líder usa todos os comandos, com todas as escolhas, clica em tudo o que aparece e
preenche os formulários. Uma officer, um membro e alguém de fora repetem. O primeiro clique em cada
botão é duplo, e quem aparece com dois botões (aprovar e recusar) é resolvido uma vez de cada jeito.
Passa por evento, regear, ticket, divisão do site, inscrição no tópico e cada tarefa automática, com
a API no ar e fora. Comando, botão e tarefa novos entram sozinhos.

O que confere: toda interação teve resposta, nada ficou rodando sem fim, nenhum erro no log que
não fosse esperado, e a prata fechou.

Uso:  python testes_banco.py test_percurso_real.py
      Com PERCURSO=arquivo.txt no ambiente, grava ali o que o bot respondeu em cada passo.
"""
import asyncio
import collections
import contextlib
import datetime
import inspect
import io
import json
import logging
import os
import re
import socket
import sys
import time
import types
from urllib.parse import urlparse

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)

# ── Nada daqui sai deste computador ───────────────────────────────────────────
REDE_FECHADA = 'rede fechada no percurso'
_resolver = socket.getaddrinfo


def so_este_pc(host, *a, **k):
    nome = host.decode() if isinstance(host, bytes) else host
    if nome in (None, '', '127.0.0.1', 'localhost', '::1'):
        return _resolver(host, *a, **k)
    raise socket.gaierror(11001, f'{REDE_FECHADA} ({nome})')


socket.getaddrinfo = so_este_pc
for nome_env in list(os.environ):
    if re.search(r'TOKEN|SECRET|WEBHOOK|SENHA|API_KEY', nome_env):
        os.environ.pop(nome_env)


def banco_so_deste_teste():
    """Outro banco, no mesmo servidor descartável: os outros testes deixam gente e prata no deles."""
    import pg8000.dbapi
    u = urlparse(os.environ['DATABASE_URL'])
    c = pg8000.dbapi.connect(host=u.hostname, port=u.port, user=u.username, password=u.password,
                             database=u.path[1:], ssl_context=True)
    c.autocommit = True
    nome = f'percurso_{os.getpid()}'
    c.cursor().execute(f'CREATE DATABASE {nome}')
    c.close()
    os.environ['DATABASE_URL'] = u._replace(path='/' + nome).geturl()


banco_so_deste_teste()

import discord  # noqa: E402
import requests  # noqa: E402
from discord.ext import tasks  # noqa: E402
from discord.http import HTTPClient  # noqa: E402
from discord.webhook.async_ import AsyncWebhookAdapter  # noqa: E402

UTC = datetime.timezone.utc
BASE = discord.utils.time_snowflake(datetime.datetime.now(UTC))
GUILDA, BOT = BASE + 1, BASE + 2
os.environ['GUILD_ID'] = str(GUILDA)

import database  # noqa: E402
import main as principal  # noqa: E402
import price_updater  # noqa: E402

bot = principal.bot
ONTEM = datetime.datetime.now() - datetime.timedelta(days=1)
AMANHA = datetime.datetime.now() + datetime.timedelta(days=1)

# O relatório e a cobrança semanais só saem depois de certo dia e hora. Para eles é sempre domingo,
# 21h de Brasília: o teste dá o mesmo resultado em qualquer dia.
DOMINGO = datetime.datetime(2026, 12, 21, 0, 0)       # a mesma hora em UTC


class Relogio(datetime.datetime):
    @classmethod
    def utcnow(cls):
        return DOMINGO


def acertar_relogio():
    """Depois de carregar: a load_extension cria o módulo de novo."""
    for nome in ('weekly_report', 'energy_notifications'):
        sys.modules[nome].datetime = types.SimpleNamespace(datetime=Relogio, timedelta=datetime.timedelta)


_numero = [BASE + 100_000]


def novo_id():
    _numero[0] += 1
    return str(_numero[0])


def agora():
    return datetime.datetime.now(UTC).isoformat()


# ── A guild: gente, cargos e canais ───────────────────────────────────────────
CARGOS = {n: BASE + 200 + i for i, n in enumerate(
    ('Líder', 'Vice Líder', 'Officer', 'Sub Officer', 'Staff', 'Recrutador', 'Puxador de Conteúdo', 'Membro',
     'Forasteiro', 'Financeiro', 'KOBRA'))}
PESSOAS = {'Ana': (BASE + 10, ['Líder', 'Membro']), 'Bia': (BASE + 11, ['Membro']),
           'Caio': (BASE + 12, ['Forasteiro']), 'Duda': (BASE + 13, ['Officer', 'Membro'])}
BIA = str(PESSOAS['Bia'][0])
TUDO, COMUM, VER = str(discord.Permissions.all().value), '104324673', 1024
CANAIS, CRIADOS = {}, {}


def canal(nome, tipo, pai=None, permissoes=()):
    cid = str(BASE + 300 + len(CANAIS))
    CANAIS[nome] = {'id': cid, 'type': tipo, 'name': nome, 'guild_id': str(GUILDA), 'position': len(CANAIS),
                    'permission_overwrites': list(permissoes), 'parent_id': pai, 'nsfw': False, 'topic': None,
                    'last_message_id': None, 'rate_limit_per_user': 0, 'flags': 0, 'bitrate': 64000, 'user_limit': 0,
                    'rtc_region': None}
    return cid


CATEGORIA = canal('🎫 Central de Atendimento', 4)
for n in ('geral', 'logs', 'financeiro', 'participar', 'tickets', 'boas-vindas', 'eventos', 'energia'):
    canal(n, 0, CATEGORIA)
VOZ_A, VOZ_B = canal('Voz A', 2, CATEGORIA), canal('Voz B', 2, CATEGORIA)
# A cópia do banco só pode ir para um canal que a guild não vê.
canal('cofre', 0, CATEGORIA, [{'id': str(GUILDA), 'type': 0, 'allow': '0', 'deny': str(VER)}])


def usuario(nome):
    eu = nome == 'KOBRA'
    return {'id': str(BOT if eu else PESSOAS[nome][0]), 'username': nome.lower(), 'global_name': None if eu else nome,
            'discriminator': '0', 'avatar': None, 'bot': eu}


def quem_e(uid):
    achado = next((usuario(n) for n, (i, _) in PESSOAS.items() if str(i) == str(uid)), None)
    return achado or {**usuario('Ana'), 'id': str(uid), 'username': 'dono', 'global_name': 'Dono'}


def membro(nome, com_usuario=True):
    eu = nome == 'KOBRA'
    m = {'nick': None if eu else f'[NM] {nome}', 'avatar': None, 'premium_since': None,
         'roles': [str(CARGOS[c]) for c in (['KOBRA'] if eu else PESSOAS[nome][1])],
         'joined_at': '2026-01-01T00:00:00+00:00', 'deaf': False, 'mute': False, 'pending': False, 'flags': 0,
         'permissions': TUDO if nome in ('Ana', 'KOBRA') else str(discord.Permissions.general().value)}
    return {**m, 'user': usuario(nome)} if com_usuario else m


def cargo(nome, cid, posicao, permissoes=COMUM):
    return {'id': str(cid), 'name': nome, 'color': 0,
            'colors': {'primary_color': 0, 'secondary_color': None, 'tertiary_color': None}, 'hoist': False,
            'icon': None, 'unicode_emoji': None, 'position': posicao, 'permissions': permissoes, 'managed': False,
            'mentionable': False, 'flags': 0}


ROLES = [cargo('@everyone', GUILDA, 0)] + [
    cargo(n, i, 30 if n == 'KOBRA' else 20 - k, TUDO if n in ('KOBRA', 'Líder') else COMUM)
    for k, (n, i) in enumerate(CARGOS.items())]
SERVIDOR = {
    'id': str(GUILDA), 'name': 'XnoMercy teste', 'icon': None, 'splash': None, 'discovery_splash': None,
    'owner_id': str(BASE + 99), 'afk_channel_id': None, 'afk_timeout': 60, 'verification_level': 1,
    'default_message_notifications': 0, 'explicit_content_filter': 0, 'emojis': [], 'stickers': [], 'features': [],
    'mfa_level': 0, 'application_id': None, 'system_channel_id': None, 'system_channel_flags': 0,
    'rules_channel_id': None, 'joined_at': '2026-01-01T00:00:00+00:00', 'large': False, 'member_count': 5,
    'vanity_url_code': None, 'description': None, 'banner': None, 'premium_tier': 0, 'premium_subscription_count': 0,
    'preferred_locale': 'pt-BR', 'public_updates_channel_id': None, 'nsfw_level': 0, 'stage_instances': [],
    'guild_scheduled_events': [], 'soundboard_sounds': [], 'premium_progress_bar_enabled': False, 'presences': [],
    'threads': [], 'channels': list(CANAIS.values()), 'roles': ROLES,
    'members': [membro(n) for n in (*PESSOAS, 'KOBRA')],
    'voice_states': [{'channel_id': VOZ_A, 'user_id': str(PESSOAS[n][0]), 'session_id': 'x', 'deaf': False,
                      'mute': False, 'self_deaf': False, 'self_mute': False, 'self_video': False, 'suppress': False,
                      'request_to_speak_timestamp': None} for n in ('Ana', 'Bia', 'Duda')],
}

# ── O Discord de mentira: recebe os pedidos do bot e responde como o de verdade ───
chamadas, mensagens, por_canal = [], {}, collections.defaultdict(list)
ABERTAS, RESPOSTAS = {}, {}      # token da interação -> onde foi, e o id da resposta original


def corpo_de(kw):
    """O JSON do pedido, venha ele direto ou dentro do formulário com arquivos."""
    corpo = kw.get('json') if kw.get('json') is not None else kw.get('payload')
    if corpo is None:
        partes = [p['value'] for p in kw.get('form') or kw.get('multipart') or [] if p.get('name') == 'payload_json']
        corpo = json.loads(partes[0]) if partes else {}
    return json.loads(json.dumps(corpo))


def numerar(componentes):
    for c in componentes:
        c.setdefault('id', len(mensagens) + 1)
        numerar(c.get('components') or [])


def mensagem(cid, corpo, autor='KOBRA', antiga=None, arquivos=()):
    m = dict(antiga or {'id': novo_id(), 'channel_id': str(cid), 'author': usuario(autor), 'timestamp': agora(),
                        'tts': False, 'content': '', 'embeds': [], 'components': [], 'attachments': [],
                        'mention_everyone': False, 'mentions': [], 'mention_roles': [], 'pinned': False, 'type': 0,
                        'flags': 0, 'edited_timestamp': None})
    for k, vazio in (('content', ''), ('embeds', []), ('components', []), ('flags', 0)):
        if k in corpo:
            m[k] = vazio if corpo[k] is None else corpo[k]
    numerar(m['components'])
    if arquivos:
        m['attachments'] = [{'id': novo_id(), 'filename': a, 'size': 10, 'url': f'https://cdn.exemplo/{a}',
                             'proxy_url': f'https://cdn.exemplo/{a}', 'content_type': 'image/png'} for a in arquivos]
    if m['id'] not in mensagens:
        por_canal[str(cid)].append(m['id'])
    mensagens[m['id']] = m
    return m


def nao_existe():
    r = types.SimpleNamespace(status=404, reason='Not Found', method='GET', url='')
    return discord.NotFound(r, {'code': 10008, 'message': 'Unknown'})


def topico(corpo, pai, tid=None):
    return {'id': str(tid or novo_id()), 'type': 11, 'name': corpo.get('name', 'topico'), 'guild_id': str(GUILDA),
            'parent_id': str(pai), 'owner_id': str(BOT), 'member_count': 1, 'message_count': 0, 'flags': 0,
            'rate_limit_per_user': 0, 'last_message_id': None, 'total_message_sent': 0,
            'thread_metadata': {'archived': bool(corpo.get('archived')), 'auto_archive_duration': 1440,
                                'locked': bool(corpo.get('locked')), 'archive_timestamp': agora(), 'create_timestamp': agora()}}


def nasceu(t):
    asyncio.get_running_loop().call_soon(bot._connection.parse_thread_create, {**t, 'newly_created': True})
    return t


def sumiu(cid):
    cn = bot.get_channel(int(cid))
    if isinstance(cn, discord.Thread):
        bot._connection.parse_thread_delete({'id': cid, 'guild_id': str(GUILDA), 'parent_id': str(cn.parent_id), 'type': 11})
    elif cn is not None:
        bot._connection.parse_channel_delete({'id': cid, 'guild_id': str(GUILDA), 'type': cn.type.value})
    CRIADOS.pop(cid, None)


def anotar(route, kw):
    """Guarda o pedido que o bot fez. Devolve o registro, o método, as partes do endereço e o corpo."""
    cam = route.url.split('/api/v10')[-1].split('?')[0]
    corpo = corpo_de(kw)
    ch = {'pedido': f'{route.method} {cam}', 'corpo': json.loads(json.dumps(corpo)),
          'arquivos': [getattr(f, 'filename', '?') for f in kw.get('files') or []]}
    chamadas.append(ch)
    return ch, route.method, cam.strip('/').split('/'), corpo


async def pedido(self, route, **kw):
    ch, metodo, p, corpo = anotar(route, kw)
    if p[0] == 'channels' and len(p) >= 3 and p[2] == 'messages':
        cid = p[1]
        if len(p) == 3 and metodo == 'GET':
            quantas = int((kw.get('params') or {}).get('limit', 50))
            return [mensagens[i] for i in reversed(por_canal[cid]) if i in mensagens][:quantas]
        if len(p) == 3:
            m = mensagem(cid, corpo, arquivos=ch['arquivos'])
            ch['msg'] = m['id']
            return m
        if p[-1] == 'threads':
            return nasceu(topico(corpo, cid, p[3]))
        if metodo == 'POST':
            return None
        m = mensagens.get(p[3])
        if m is None and len(p) == 4:
            raise nao_existe()
        if metodo == 'PATCH':
            ch['msg'] = m['id']
            return mensagem(cid, corpo, antiga=m)
        if metodo == 'DELETE' and len(p) == 4:
            mensagens.pop(p[3], None)
            return None
        return m if metodo == 'GET' else None
    if p[0] == 'channels' and p[-1] == 'threads' and metodo == 'POST':
        return nasceu(topico(corpo, p[1]))
    if p[0] == 'channels' and len(p) == 2:
        cn = bot.get_channel(int(p[1]))
        if cn is None:
            raise nao_existe()
        if metodo == 'DELETE':
            return sumiu(p[1])
        if isinstance(cn, discord.Thread):
            return topico({'name': cn.name, **corpo}, cn.parent_id, cn.id)
        return {**canal_no_discord(p[1]), **{k: v for k, v in corpo.items() if v is not None}}
    if p[0] == 'guilds' and p[-1] == 'channels' and metodo == 'POST':
        cid = novo_id()
        CRIADOS[cid] = {**CANAIS['geral'], 'id': cid, 'name': corpo['name'], 'type': corpo.get('type', 0),
                        'parent_id': corpo.get('parent_id'), 'permission_overwrites': corpo.get('permission_overwrites') or []}
        return CRIADOS[cid]
    if p[0] == 'guilds' and 'members' in p and metodo in ('GET', 'PATCH') and len(p) >= 4:
        achado = next((n for n, (i, _) in PESSOAS.items() if p[3] == str(i)), None)
        if achado is None:
            raise nao_existe()
        return membro(achado)
    if p[0] == 'guilds' and p[-1] == 'roles' and metodo == 'POST':
        return cargo(corpo.get('name', 'novo'), novo_id(), 1)
    if p == ['users', '@me', 'channels']:
        return {'id': novo_id(), 'type': 1, 'last_message_id': None, 'recipients': [quem_e(corpo['recipient_id'])]}
    if p[0] == 'users' and metodo == 'GET' and len(p) == 2:
        return quem_e(p[1])
    return [] if p[0] == 'applications' and metodo == 'PUT' else None


async def pedido_de_resposta(self, route, session, **kw):
    """As respostas às interações: /interactions/<id>/<token>/callback e /webhooks/<bot>/<token>/..."""
    ch, metodo, p, corpo = anotar(route, kw)
    token = p[2]
    onde = ABERTAS[token]
    if p[0] == 'interactions':
        dados, tipo, m = corpo.get('data') or {}, corpo['type'], None
        if tipo == 4:                                   # mensagem
            m = mensagem(onde['canal'], dados, arquivos=ch['arquivos'])
        elif tipo == 5:                                 # "pensando..."
            m = mensagem(onde['canal'], {'flags': (dados.get('flags') or 0) | 128})
        elif tipo in (6, 7):                            # mexe na mensagem do botão
            m = mensagens.get(onde['mensagem'])
            if tipo == 7 and m:
                m = mensagem(onde['canal'], dados, antiga=m)
        if m:
            RESPOSTAS[token] = ch['msg'] = m['id']
        r = {'interaction': {'id': p[1], 'type': 2, 'response_message_id': m and m['id'], 'response_message_loading': tipo == 5,
                             'response_message_ephemeral': bool((dados.get('flags') or 0) & 64)}}
        if tipo not in (8, 9):
            r['resource'] = {'type': tipo, **({'message': m} if m and tipo in (4, 7) else {})}
        return r
    if metodo == 'POST':
        m = mensagem(onde['canal'], corpo, arquivos=ch['arquivos'])
        ch['msg'] = m['id']
        return m
    m = mensagens.get(RESPOSTAS.get(token) if p[-1] == '@original' else p[-1])
    if m is None:
        raise nao_existe()
    ch['msg'] = m['id']
    if metodo == 'PATCH':
        return mensagem(onde['canal'], {**corpo, 'flags': m['flags'] & ~128}, antiga=m, arquivos=ch['arquivos'])
    if metodo == 'DELETE':
        mensagens.pop(m['id'], None)
        return None
    return m


HTTPClient.request = pedido
AsyncWebhookAdapter.request = pedido_de_resposta

# ── A API do Albion, a de preços e o site, de mentira ─────────────────────────
NO_AR = {'api': True}
EQUIPADO = {'MainHand': 'T8_MAIN_SWORD', 'OffHand': 'T8_OFF_SHIELD', 'Head': 'T8_HEAD_PLATE_SET1',
            'Armor': 'T8_ARMOR_PLATE_SET1', 'Shoes': 'T8_SHOES_PLATE_SET1'}


def jogador(n):
    na_guild = n != 'Caio'
    return {'Id': 'p' + n, 'Name': n, 'GuildId': 'gXNM' if na_guild else '', 'GuildName': 'XnoMercy' if na_guild else '',
            'KillFame': 1000, 'DeathFame': 10}


def requests_get(url, params=None, **kw):
    if not NO_AR['api']:
        raise requests.exceptions.ConnectionError(REDE_FECHADA)
    corpo = {}
    if '/search?q=' in url:
        q = requests.utils.unquote(url.split('q=')[1]).lower()
        corpo = {'players': [jogador(n) for n in PESSOAS if n.lower() == q],
                 'guilds': [{'Id': 'gXNM', 'Name': 'XnoMercy'}] if 'xnomercy' in q else []}
    elif url.endswith('/members'):      # Bia fica de fora: está no Discord e saiu da guild no jogo
        corpo = [jogador(n) for n in ('Ana', 'Duda', *(f'Membro{i:02d}' for i in range(43)))]
    elif url.endswith('/deaths'):
        corpo = [{'EventId': 900000 + i, 'Killer': {'Name': 'Rival', 'GuildName': 'Outra'},
                  'TimeStamp': (datetime.datetime.now(UTC) - datetime.timedelta(hours=1 + i)).strftime('%Y-%m-%dT%H:%M:%S.000000000Z'),
                  'Victim': {'Name': url.split('/p')[-1].split('/')[0], 'GuildName': 'XnoMercy',
                             'Equipment': {k: {'Type': v, 'Count': 1, 'Quality': 1} for k, v in EQUIPADO.items()}}} for i in range(2)]
    elif '/guilds/' in url:
        corpo = {'Id': 'gXNM', 'Name': 'XnoMercy', 'MemberCount': 45}
    elif '/players/' in url:
        corpo = jogador(url.split('/p')[-1])
    elif 'stats/prices/' in url:
        corpo = [{'item_id': i.removesuffix('.json'), 'city': 'Lymhurst', 'quality': q, 'sell_price_min': 250000,
                  'sell_price_max': 300000, 'buy_price_max': 200000, 'sell_price_min_date': agora()[:19]}
                 for i in url.split('prices/')[1].split('?')[0].split(',') for q in range(1, 6)]
    r = requests.Response()
    r.status_code, r.url, r._content = 200, url, json.dumps(corpo).encode()
    return r


requests.get = price_updater._session.get = requests_get
price_updater.ALL_ITEMS = ['T4_BAG', *EQUIPADO.values()]      # a rodada de verdade busca milhares de itens

# ── Esperas de até 30 s passam na hora; as longas ficam de fundo ──────────────
_dormir = asyncio.sleep


async def dormir(t, *a, **k):
    return await _dormir(0 if t <= 30 else t, *a, **k)


asyncio.sleep = dormir
time.sleep = lambda t: None


class Avisos(logging.Handler):
    """O que a discord.py avisaria no log (erro num evento, tarefa que caiu) conta como erro do passo."""

    def emit(self, r):
        print('[log] ' + self.format(r), file=sys.stderr)


logging.getLogger().addHandler(Avisos(logging.WARNING))

# ── Fazer uma coisa e esperar o bot terminar ──────────────────────────────────
passos = []


def de_fundo(tarefa):
    """O que fica ligado para sempre: prazo dos botões, tarefas repetidas, preços e vigia."""
    q = tarefa.get_coro().__qualname__
    return 'timeout' in q or q in ('Loop._loop', 'start_price_updater', '_vigia_de_saude') or '_conferir_paineis' in q


async def passo(rotulo, faz, espera=8.0):
    antes, n, log = asyncio.all_tasks(), len(chamadas), io.StringIO()

    def abertas():
        return [t for t in asyncio.all_tasks() - antes if not t.done() and not de_fundo(t)]
    with contextlib.redirect_stderr(log), contextlib.redirect_stdout(io.StringIO()):
        r = faz()
        if inspect.isawaitable(r):
            await asyncio.wait_for(r, 60)
        fim = time.monotonic() + espera
        while abertas() and time.monotonic() < fim:
            await asyncio.wait(abertas(), timeout=0.2, return_when=asyncio.FIRST_COMPLETED)
    p = {'passo': rotulo, 'chamadas': chamadas[n:], 'erros': [x for x in log.getvalue().splitlines() if x.strip()],
         'presas': [t.get_coro().__qualname__ for t in abertas()], 'api': NO_AR['api']}
    passos.append(p)
    return p


def canal_no_discord(cid):
    return next((c for c in CANAIS.values() if c['id'] == str(cid)), None) or CRIADOS.get(str(cid)) or CANAIS['geral']


async def interagir(rotulo, tipo, quem, dados, cid=None, msg=None, vezes=1):
    """Um comando, clique ou formulário. Com vezes=2 chegam dois iguais, juntos: o clique duplo."""
    cid = str(cid or CANAIS['geral']['id'])
    ch = bot.get_channel(int(cid))
    cargas = []
    for _ in range(vezes):
        token = f'tok{len(ABERTAS)}'
        ABERTAS[token] = {'canal': cid, 'mensagem': msg and msg['id']}
        cargas.append({
            'id': novo_id(), 'application_id': str(BOT), 'type': tipo, 'data': json.loads(json.dumps(dados)), 'guild_id': str(GUILDA),
            'guild': {'id': str(GUILDA), 'features': [], 'locale': 'pt-BR'}, 'channel_id': cid,
            'channel': topico({'name': ch.name}, ch.parent_id, ch.id) if isinstance(ch, discord.Thread) else canal_no_discord(cid),
            'member': membro(quem), 'token': token, 'version': 1, 'app_permissions': TUDO, 'locale': 'pt-BR',
            'guild_locale': 'pt-BR', 'entitlements': [], 'authorizing_integration_owners': {'0': str(GUILDA)}, 'context': 0,
            'attachment_size_limit': 10485760, **({'message': json.loads(json.dumps(msg))} if msg else {})})
    p = await passo(f'{rotulo}{" 2x" if vezes > 1 else ""} [{quem}]', lambda: [bot._connection.parse_interaction_create(c) for c in cargas] and None)
    p['tokens'] = [c['token'] for c in cargas]
    return p


async def falar(quem, texto, cid, arquivos=()):
    m = mensagem(cid, {'content': texto}, autor=quem, arquivos=arquivos)
    carga = {**m, 'guild_id': str(GUILDA), 'member': membro(quem, False), 'nonce': None}
    return await passo(f'mensagem "{texto}" [{quem}]', lambda: bot._connection.parse_message_create(carga))


# ── Preencher: o que a pessoa digitaria em cada campo, pelo nome dele ─────────
CAMPOS = (('tier', '8.0'), ('build (', 'Espada Larga, Escudo, Elmo, Peito, Bota'), ('qual item', 'Bota de Soldado'),
          ('nome do evento', 'Ava de teste'), ('discord_id', BIA), ('valor', '1.000.000'), ('reparo', '0'),
          ('usuarios', f'<@{BIA}>'), ('usuario', '[NM] Bia'), ('nick', 'Bia'), ('item', 'T4_BAG'), ('titulo', 'Título de teste'),
          ('mensagem', 'Mensagem de teste {mention}'), ('motivo', 'motivo de teste'), ('data', f'{ONTEM:%d/%m}'),
          ('dia', f'{ONTEM:%d/%m}'), ('confirmar', 'SIM'), ('slot', '3'))


def digitar(nome):
    return next((v for trecho, v in CAMPOS if trecho in nome.lower()), 'teste')


def opcoes(cmd, escolha):
    """As opções do comando: a escolha pedida das listas e um valor plausível no resto."""
    ops, resolvidos = [], collections.defaultdict(dict)
    for prm in cmd.parameters:
        t = prm.type.value
        if prm.choices:
            v = prm.choices[escolha % len(prm.choices)].value
        elif t == 3:
            v = digitar(prm.name)
        elif t == 4:
            v = max(1, int(prm.min_value or 1))
        elif t == 5:
            v = True
        elif t == 6:
            v = BIA
            resolvidos['users'][v], resolvidos['members'][v] = usuario('Bia'), membro('Bia', False)
        elif t == 7:
            if discord.ChannelType.voice in (prm.channel_types or ()):
                c = CANAIS['Voz B' if ops else 'Voz A']
            else:
                c = CANAIS['cofre' if any(o['value'] == 'channel_backup' for o in ops) else 'logs']
            v = c['id']
            resolvidos['channels'][v] = {**c, 'permissions': TUDO}
        elif t == 8:
            v = str(CARGOS['Staff'])
            resolvidos['roles'][v] = next(x for x in ROLES if x['id'] == v)
        elif t == 10:
            v = 5.0
        else:
            continue
        ops.append({'name': prm.name, 'type': t, 'value': v})
    return ops, dict(resolvidos)


def preencher(dados):
    campos = []
    for linha in dados['components']:
        for c in linha.get('components') or [linha['component']]:
            rot = c.get('label') or linha.get('label') or ''
            v = c.get('value') or ('100' if re.search(r'particip|quant|qtd', rot, re.I) else BIA if 'ID do' in rot else digitar(rot))
            campos.append({'type': 1, 'components': [{'type': 4, 'custom_id': c['custom_id'], 'value': v[:c.get('max_length') or 4000]}]})
    return campos


# ── Seguir: clicar em tudo o que apareceu, e no que cada clique abrir ─────────
vistos = collections.Counter()
VEZES = 3                        # o mesmo botão, no máximo 3 vezes: o segundo clique também tem que ter resposta


def interativos(componentes):
    for c in componentes:
        if c['type'] == 1:
            yield from interativos(c['components'])
        elif c['type'] in (2, 3, 5, 6, 7, 8) and not c.get('disabled') and c.get('custom_id'):
            yield c


def tipo_do_botao(c):
    """Sem o número do pedido e sem o código sorteado, que mudam a cada mensagem."""
    return re.sub(r'\d+', '#', re.sub(r'[0-9a-f]{32}', '<x>', c['custom_id'])) + '|' + str(c.get('label') or c.get('placeholder') or '')


def ja_deu(c, pergunta=''):
    chave = tipo_do_botao(c) + pergunta
    vistos[chave] += 1
    return vistos[chave] > VEZES, vistos[chave]


def escolher(c, vez):
    d = {'custom_id': c['custom_id'], 'component_type': c['type']}
    if c['type'] == 3:
        d['values'] = [c['options'][(vez - 1) % len(c['options'])]['value']]
    elif c['type'] in (5, 7):
        d.update(values=[BIA], resolved={'users': {BIA: usuario('Bia')}, 'members': {BIA: membro('Bia', False)}})
    elif c['type'] == 6:
        alvo = str(CARGOS['Staff'])
        d.update(values=[alvo], resolved={'roles': {alvo: next(x for x in ROLES if x['id'] == alvo)}})
    elif c['type'] == 8:
        alvo = CANAIS['logs']
        d.update(values=[alvo['id']], resolved={'channels': {alvo['id']: {**alvo, 'permissions': TUDO}}})
    return d


async def clicar_em_tudo(msg_id, quem, nivel=0):
    # A mensagem como a pessoa a viu: se um clique já a mudou, o próximo chega atrasado e tem que ter
    # resposta do mesmo jeito.
    m = mensagens.get(msg_id)
    botoes = list(interativos(m['components'])) if m else []
    iguais = ' '.join(tipo_do_botao(c) for c in botoes)
    if len(botoes) > 1:         # a segunda mensagem igual vai de trás para a frente: recusa antes de aprovar
        vistos[iguais] += 1
        botoes = botoes[::-1] if vistos[iguais] % 2 == 0 else botoes
    for c in botoes:
        # O "Cancelar" do /pagar_saldo não é o do /transferir_saldo, mesmo escrito igual.
        chega, vez = ja_deu(c, iguais if c.get('label') == '❌ Cancelar' else '')
        if chega or msg_id not in mensagens:
            continue
        rotulo, d = f'clique "{c.get("label") or c.get("placeholder") or c["custom_id"]}"', escolher(c, vez)
        if 'Enviar pedido' in rotulo and vez == 1:      # primeiro sem o print da morte, depois com ele
            await interagir(rotulo + ' sem print', 3, quem, d, m['channel_id'], m)
            await falar(quem, 'print da morte', m['channel_id'], arquivos=('morte.png',))
        await seguir(await interagir(rotulo, 3, quem, d, m['channel_id'], m, vezes=2 if vez == 1 else 1), quem, m['channel_id'], nivel + 1)


async def seguir(p, quem, cid, nivel=0):
    if nivel > 6:
        return
    for ch in list(p['chamadas']):
        if ch['corpo'].get('type') == 9 and '/callback' in ch['pedido']:
            dados = ch['corpo']['data']
            vistos['form|' + dados['title']] += 1
            if vistos['form|' + dados['title']] <= VEZES:
                envio = {'custom_id': dados['custom_id'], 'components': preencher(dados)}
                await seguir(await interagir(f'formulário "{dados["title"]}"', 5, quem, envio, cid), quem, cid, nivel + 1)
        elif ch.get('msg') in mensagens:
            await clicar_em_tudo(ch['msg'], quem, nivel)


async def comando(nome, quem, escolha=0, cid=None):
    cmd = bot.tree.get_command(nome)
    ops, resolvidos = opcoes(cmd, escolha)
    dados = {'id': novo_id(), 'name': nome, 'type': 1, 'options': ops, 'guild_id': str(GUILDA), 'resolved': resolvidos}
    for o, prm in zip(ops, cmd.parameters) if escolha == 0 else ():
        if prm.autocomplete:
            await interagir(f'sugestões de {o["name"]} em /{nome}', 4, quem, {**dados, 'options': [{**o, 'focused': True}]}, cid)
    escrito = ''.join(f' {o["name"]}={o["value"]}' for o in ops if o['type'] in (3, 4, 5, 10))
    await seguir(await interagir(f'/{nome}{escrito}', 2, quem, dados, cid), quem, cid)


# ── O banco: as tabelas que quem cria é o site, e um pouco de tudo ────────────
TABELAS_DO_SITE = """
CREATE TABLE app_users (id SERIAL PRIMARY KEY, username TEXT NOT NULL, password_hash TEXT NOT NULL, is_admin INTEGER DEFAULT 0,
    access_tracker INTEGER DEFAULT 1, access_craft INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT now());
CREATE TABLE builds (id SERIAL PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'geral', description TEXT DEFAULT '',
    items_json TEXT DEFAULT '{}', created_by TEXT DEFAULT '', created_at TIMESTAMP DEFAULT now(), funcao TEXT DEFAULT '');
CREATE TABLE energy_records (id SERIAL PRIMARY KEY, recorded_at TIMESTAMP NOT NULL, player TEXT NOT NULL, reason TEXT DEFAULT '',
    amount INTEGER DEFAULT 0);
CREATE TABLE items_catalog (unique_name TEXT PRIMARY KEY, name_pt TEXT DEFAULT '', name_en TEXT DEFAULT '', tier INTEGER DEFAULT 0,
    category TEXT DEFAULT '', updated_at TIMESTAMP DEFAULT now());
CREATE TABLE pending_logs (id SERIAL PRIMARY KEY, message TEXT NOT NULL, created_at TIMESTAMP DEFAULT now());
CREATE TABLE regear_compra_marca (item_id INTEGER NOT NULL, idx INTEGER NOT NULL, unidade INTEGER NOT NULL,
    marcado_por TEXT DEFAULT '', marcado_em TIMESTAMP DEFAULT now(), PRIMARY KEY (item_id, idx, unidade));
CREATE TABLE regear_historico (id SERIAL PRIMARY KEY, pedido_id INTEGER NOT NULL, acao TEXT NOT NULL, quem TEXT DEFAULT '',
    detalhe TEXT DEFAULT '', quando TIMESTAMP DEFAULT now());
CREATE TABLE site_config (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE site_sections (id SERIAL PRIMARY KEY, title TEXT DEFAULT '', description TEXT DEFAULT '', image_url TEXT DEFAULT '',
    order_index INTEGER DEFAULT 0);
"""
SALDO_INICIAL = 5_000_000


def sql(texto, args=()):
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute(texto, args)
        linhas = c.fetchall() if c.description else []
        conn.commit()
        return linhas
    finally:
        database.release(conn)


def semear():
    database.init_db()
    price_updater._init_table()
    for tabela in TABELAS_DO_SITE.split(';'):
        if tabela.strip():
            sql(tabela)
    # A extensão unaccent não vem no Postgres descartável deste PC.
    sql("CREATE OR REPLACE FUNCTION unaccent(text) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT translate($1, "
        "'áàâãäéèêëíìîïóòôõöúùûüçÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', 'aaaaaeeeeiiiiooooouuuucAAAAAEEEEIIIIOOOOOUUUUC') $$")
    for u, n in (('T8_MAIN_SWORD', 'Espada Larga do Ancião'), ('T8_OFF_SHIELD', 'Escudo do Ancião'),
                 ('T8_HEAD_PLATE_SET1', 'Elmo de Soldado do Ancião'), ('T8_ARMOR_PLATE_SET1', 'Armadura de Soldado do Ancião'),
                 ('T8_SHOES_PLATE_SET1', 'Botas de Soldado do Ancião'), ('T4_BAG', 'Bolsa do Adepto')):
        sql('INSERT INTO items_catalog (unique_name, name_pt, name_en, tier) VALUES (%s, %s, %s, %s)', (u, n, n, int(u[1])))
        sql("INSERT INTO prices_cache (item_id, city, quality, sell_min, date_sell) VALUES (%s, 'Lymhurst', 1, 250000, %s)", (u, agora()[:19]))
    itens = dict(zip(('main_hand', 'off_hand', 'head', 'armor', 'shoes'), EQUIPADO.values()))
    itens = json.dumps({k: {'item_id': v, 'nome': v} for k, v in itens.items()})
    for nome, func, comp in (('Espada tank', 'tank', 'Clap de teste'), ('Espada dps', 'dps', 'Clap de teste'),
                             ('Espada healer', 'healer', 'Brawl de teste')):
        sql('INSERT INTO builds (name, category, items_json, funcao) VALUES (%s, %s, %s, %s)', (nome, comp, itens, func))
    for n in ('Ana', 'Bia', 'Duda'):
        sql('INSERT INTO players (discord_id, username, balance, total_earned) VALUES (%s, %s, %s, %s)',
            (str(PESSOAS[n][0]), f'[NM] {n}', SALDO_INICIAL, SALDO_INICIAL))
    for minuto, n, v in ((1, 'Bia', -500), (2, '[NM] Duda', 300)):
        sql("INSERT INTO energy_records (recorded_at, player, reason, amount) VALUES (%s, %s, 'teste', %s)", (f'{ONTEM:%Y-%m-%d} 10:0{minuto}:00', n, v))
    sql("INSERT INTO site_config (key, value) VALUES ('energy_weekly_enabled', '1') ON CONFLICT (key) DO UPDATE SET value = '1'")
    vagas = json.dumps([{'name': n} for n in ('Tank', 'Healer', 'DPS', 'Suporte')])
    sql("INSERT INTO scheduled_events (title, description, channel_id, slots, scheduled_time, status, created_by, ping_type) "
        "VALUES ('CTA de teste', 'Mass 20:45', %s, %s, %s, 'pending_post', '[NM] Ana', 'none')",
        (CANAIS['eventos']['id'], vagas, f'{AMANHA:%Y-%m-%d}T21:00'))
    ev = sql("INSERT INTO scheduled_events (title, channel_id, slots, scheduled_time, status, created_by) "
             "VALUES ('Ava paga', %s, %s, %s, 'pending_split', '[NM] Ana') RETURNING id",
             (CANAIS['eventos']['id'], vagas, f'{ONTEM:%Y-%m-%d}T21:00'))[0][0]
    gente = json.dumps([{'name': f'[NM] {n}', 'discord_id': str(PESSOAS[n][0]), 'pct': 100, 'amount': 1000000} for n in ('Bia', 'Duda')])
    for _ in range(3):              # a primeira é aprovada, a segunda recusada, a terceira aprovada
        sql("INSERT INTO pending_splits (event_id, total_loot, repair_cost, guild_tax_pct, vendor_tax_pct, per_player, num_players, "
            "participants_json, submitted_by) VALUES (%s, 2400000, 0, 10, 6.8, 1000000, 2, %s, '[NM] Ana')", (ev, gente))
    sql("INSERT INTO pending_logs (message) VALUES ('Aviso de teste do site')")


# ── O percurso ────────────────────────────────────────────────────────────────
def com_botao(comeco):
    """A mensagem mais nova que tem o botão com esse começo, e o botão."""
    return next(((m, c) for m in reversed(list(mensagens.values())) for c in interativos(m['components'])
                 if c['custom_id'].startswith(comeco)), (None, None))


async def evento_de_voz(ate_o_fim):
    """A líder cria pelo painel, três pessoas entram (uma tenta duas vezes) e, se pedido, vai até o depósito."""
    m, c = com_botao('xnm:criar_evento')
    p = await interagir('abrir "Criar Evento"', 3, 'Ana', escolher(c, 1), m['channel_id'], m)
    dados = next(x['corpo']['data'] for x in p['chamadas'] if x['corpo'].get('type') == 9)
    p = await interagir('formulário "Criar Evento" preenchido', 5, 'Ana', {'custom_id': dados['custom_id'], 'components': preencher(dados)}, m['channel_id'])
    cid = [x['id'] for x in CRIADOS.values() if x['name'].startswith('event-')][-1]
    m, c = com_botao('xnm:join_')
    for quem in ('Bia', 'Duda', 'Duda', 'Caio'):
        await interagir('entrar no evento', 3, quem, escolher(c, 1), m['channel_id'], m)
    if ate_o_fim:
        for nome in ('atualizar_participacao', 'simular_evento', 'depositar_evento', 'depositar_evento', 'extrato_dia'):
            await comando(nome, 'Ana', cid=cid)
    await seguir(p, 'Ana', cid)


async def tarefas_automaticas(rotulo):
    """Uma volta de cada tarefa repetida do bot (@tasks.loop), agora, sem esperar a vez dela."""
    for nome, cog in sorted(bot.cogs.items()):
        for atributo in sorted(dir(type(cog))):
            if isinstance(getattr(type(cog), atributo, None), tasks.Loop):
                await seguir(await passo(f'tarefa {nome}.{atributo} ({rotulo})', lambda: getattr(cog, atributo).coro(cog)), 'Ana', None)


async def ticket_sem_canal():
    """A staff apaga à mão o canal de um ticket. A pessoa tem que conseguir abrir outro."""
    m, c = com_botao('xnm:ticket_suporte')

    async def abrir():
        await interagir('abrir ticket de suporte', 3, 'Bia', escolher(c, 1), m['channel_id'], m)
        return sql("SELECT channel_id FROM tickets WHERE discord_id=%s AND ticket_type='suporte' AND status='open'", (BIA,))
    antes = await abrir()
    await passo('canal do ticket apagado à mão', lambda: sumiu(antes[0][0]))
    return antes, await abrir()


slots_da_bia = []               # depois do /adicionar_no_ping, de reabrir e de apagar o evento
escrever_no_topico = []         # o pedido que o bot faz ao Discord para escrever no tópico do evento


def slots_dela():
    return [n for n, in sql('SELECT slot_number FROM slot_assignments WHERE discord_id = %s', (BIA,))]


async def percorrer():
    semear()                        # antes de carregar: em produção as tabelas já existem quando o bot liga
    for cog in principal.COGS:
        await passo(f'carregar {cog}', lambda: bot.load_extension(cog))
    acertar_relogio()
    bot._connection._add_guild_from_data(json.loads(json.dumps(SERVIDOR)))
    await passo('bot no ar', lambda: bot.dispatch('ready'), espera=20)
    # configurar_canal primeiro: sem canal configurado, metade do resto só responde "configure o canal".
    nomes = sorted((c.name for c in bot.tree.get_commands() if hasattr(c, 'parameters')), key=lambda n: (n != 'configurar_canal', n))

    for nome in nomes:
        for k in range(max([len(p.choices) for p in bot.tree.get_command(nome).parameters] or [0]) or 1):
            await comando(nome, 'Ana', k)
    for nome in nomes:
        await comando(nome, 'Duda')
    await passo('rodada de preços', lambda: price_updater.update_prices_once(), espera=20)
    await evento_de_voz(ate_o_fim=True)
    await evento_de_voz(ate_o_fim=False)
    await tarefas_automaticas('com dados')

    for th in list(bot.get_guild(GUILDA).threads):          # inscrição no tópico do evento
        for quem, texto in (('Bia', '1'), ('Duda', '1'), ('Duda', '2'), ('Bia', '-1'), ('Bia', '99'),
                            ('Ana', f'-2 <@{PESSOAS["Duda"][0]}>'), ('Bia', 'oi'), ('Ana', '3'), ('Ana', '-3')):
            await falar(quem, texto, th.id)
        escrever_no_topico.append(f'POST /channels/{th.id}/messages')
        await comando('adicionar_no_ping', 'Ana', cid=th.id)    # a Bia, no slot 3, de onde a Ana acabou de sair
        await comando('conferencia', 'Ana', cid=th.id)
    slots_da_bia.append(slots_dela())

    vistos.clear()                                          # quem não lidera, nos mesmos painéis e comandos
    for mid in [i for i, m in mensagens.items() if m['components'] and m['author']['bot']]:
        for quem in ('Bia', 'Caio'):
            await clicar_em_tudo(mid, quem, nivel=2)
    for nome in nomes:
        await comando(nome, 'Bia')
        await comando(nome, 'Caio')

    tickets = await ticket_sem_canal()
    for cid in list(CRIADOS):                               # os pedidos de regear, do print ao pagamento
        await falar('Bia', 'print da morte', cid, arquivos=('morte.png',))
    vistos.clear()
    for mid in [i for i, m in mensagens.items() if 'xnm:rg:' in json.dumps(m['components'])]:
        for quem in ('Ana', 'Bia', 'Duda'):
            await clicar_em_tudo(mid, quem, nivel=1)

    for estado in ('pending_reopen', 'pending_delete'):     # o que o site pede pelo banco
        sql("UPDATE scheduled_events SET status = %s WHERE title = 'CTA de teste'", (estado,))
        await tarefas_automaticas(estado)
        slots_da_bia.append(slots_dela())
    for tipo, quem in (('member_join', 'Caio'), ('member_remove', 'Bia')):
        await passo(f'{tipo} [{quem}]', lambda: bot.dispatch(tipo, bot.get_guild(GUILDA).get_member(PESSOAS[quem][0])))
    await passo('reconexão', lambda: bot.dispatch('ready'), espera=20)

    NO_AR['api'] = False                                    # Albion, preços e site fora do ar, e depois de volta
    for nome in ('registrar', 'albion_register', 'conferir_amigos', 'diag_albion', 'regear_lista', 'preco'):
        await comando(nome, 'Ana')
    await comando('albion_register', 'Caio')
    for _ in range(4):
        await tarefas_automaticas('fora do ar')
    NO_AR['api'] = True
    await tarefas_automaticas('voltou')
    return nomes, tickets


async def rodar():
    async with bot:
        bot.http._HTTPClient__session = object()
        bot._connection.user = discord.ClientUser(state=bot._connection, data={**usuario('KOBRA'), 'verified': True, 'mfa_enabled': False, 'flags': 0})
        bot._connection.application_id = BOT
        try:
            return await percorrer()
        finally:
            for t in asyncio.all_tasks() - {asyncio.current_task()}:
                t.cancel()
            bot.http._HTTPClient__session = None


comandos, tickets = asyncio.run(rodar())


# ── O que conferir ────────────────────────────────────────────────────────────
falhas = 0


def checar(cond, rotulo):
    global falhas
    if not cond:
        falhas += 1
    print(f"  {'ok   ' if cond else 'FALHA'}  {rotulo}")


def textos(o):
    """Tudo o que se lê numa mensagem ou resposta."""
    if isinstance(o, str):
        yield o
    for v in o.values() if isinstance(o, dict) else o if isinstance(o, list) else ():
        yield from textos(v)


def respostas(p):
    return ' | '.join(t for ch in p['chamadas'] for t in textos(ch['corpo']))


def achar(comeco):
    return [p for p in passos if p['passo'].startswith(comeco)]


if os.environ.get('PERCURSO'):
    with open(os.environ['PERCURSO'], 'w', encoding='utf-8') as f:
        for p in passos:
            print(p['passo'], *(f'\n    {ch["pedido"]}  {" | ".join(textos(ch["corpo"]))[:400]!r}' for ch in p['chamadas']),
                  *(f'\n    log: {e}' for e in p['erros']), file=f)

cliques = [p for p in passos if p['passo'].startswith(('clique', 'formulário'))]
print(f'  {len(passos)} passos: {len(comandos)} comandos, {len(cliques)} cliques e formulários, {len(chamadas)} pedidos ao Discord')
checar(len(comandos) >= 42 and len(cliques) >= 100,
       f'o percurso passou pelo bot inteiro: 42 comandos e 100 cliques, ou mais ({len(comandos)} e {len(cliques)})')

mudas = [p['passo'] for p in passos for tk in p.get('tokens', ()) if not any(f'/{tk}/callback' in ch['pedido'] for ch in p['chamadas'])]
checar(not mudas, f'todo comando, clique e formulário teve resposta ({len(mudas)} sem: {mudas[:3]})')
presas = [(p['passo'], p['presas'][0]) for p in passos if p['presas']]
checar(not presas, f'nada ficou rodando sem fim ({len(presas)}: {presas[:3]})')
# Com a API fora do ar, o log pode dizer isso. Qualquer outra linha de erro é defeito.
erros = [(p['passo'], e) for p in passos for e in p['erros'] if p['api'] or REDE_FECHADA not in e]
checar(not erros, f'nenhum erro inesperado no log ({len(erros)}: {erros[:2]})')
quebradas = [(p['passo'], t[:80]) for p in passos for ch in p['chamadas'] for t in textos(ch['corpo'])
             if 'erro inesperado' in t or 'Traceback' in t or 'undefined' in t]
checar(not quebradas, f'ninguém recebeu "erro inesperado" ({len(quebradas)}: {quebradas[:2]})')

# O código que o Discord manda quando a pessoa escolhe a sugestão da lista (T4_BAG).
p = achar('/preco item=T4_BAG')[0]
checar('Bolsa do Adepto' in respostas(p), f'/preco item=T4_BAG acha o item da sugestão ({respostas(p)[:80]!r})')

movs = sql('SELECT p.username, t.type, t.amount, t.description FROM transactions t JOIN players p ON p.discord_id = t.discord_id ORDER BY t.id')
for nome, saldo, ganho in sql('SELECT username, balance, total_earned FROM players ORDER BY username'):
    dela = [(t, float(v)) for quem, t, v, _ in movs if quem == nome]
    checar(float(saldo) == SALDO_INICIAL + sum(v for _, v in dela), f'{nome}: o saldo é o inicial mais o extrato ({saldo})')
    checar(float(ganho) == SALDO_INICIAL + sum(v for t, v in dela if t in ('loot', 'bonus')), f'{nome}: o total ganho é o inicial mais loot e bônus ({ganho})')
vezes = collections.Counter((quem, t, d.split(':')[-1].strip()) for quem, t, _, d in movs if t == 'loot')
checar(vezes == {('[NM] Ana', 'loot', 'Ava de teste'): 1, ('[NM] Bia', 'loot', 'Ava de teste'): 1, ('[NM] Duda', 'loot', 'Ava de teste'): 1,
                 ('[NM] Bia', 'loot', 'Ava paga'): 2, ('[NM] Duda', 'loot', 'Ava paga'): 2},
       f'cada divisão aprovada pagou cada pessoa uma vez, mesmo com clique duplo em Aprovar ({dict(vezes)})')
transf = [(quem, float(v)) for quem, t, v, _ in movs if t.startswith('transfer')]
checar(transf == [('[NM] Ana', -1000000.0), ('[NM] Bia', 1000000.0)], f'/transferir_saldo: saiu de uma e entrou na outra, uma vez ({transf})')
pergunta = achar('/transferir_saldo valor=')[0]
checar('Realizada' not in respostas(pergunta), 'e só depois do clique em "Transferir"')
pagos = [(quem, t, float(v)) for quem, t, v, _ in movs if t in ('payment', 'withdrawal')]
checar([(quem, t) for quem, t, _ in pagos] == [('[NM] Bia', 'payment'), ('[NM] Bia', 'withdrawal')] and pagos[0][2] == -1000000,
       f'/pagar_saldo e /zerar_saldo: uma vez cada, mesmo com clique duplo, e nada quando alguém cancela ({pagos})')
for nome, feito in (('/pagar_saldo ', 'Pagamento Realizado'), ('/zerar_saldo ', 'Saldo Zerado')):
    checar(feito not in respostas(achar(nome)[0]), f'{nome.strip()}: o Enter só abre a pergunta')

checar(slots_da_bia == [[3], [3], []], f'/adicionar_no_ping: a Bia entra no slot 3 e continua nele ao reabrir o evento ({slots_da_bia})')
avisos = [ch['corpo'] for p in achar('/adicionar_no_ping') for ch in p['chamadas'] if ch['pedido'] in escrever_no_topico]
checar(len(avisos) == 1 and f'<@{BIA}>' in avisos[0]['content'] and avisos[0]['allowed_mentions']['parse'] == []
       and [str(u) for u in avisos[0]['allowed_mentions']['users']] == [BIA], f'e o tópico avisa só a Bia ({avisos})')
sugeridos = [[c['name'] for c in ch['corpo']['data']['choices']] for p in achar('sugestões de slot em /adicionar_no_ping')
             for ch in p['chamadas'] if ch['corpo'].get('type') == 8]
checar(['3. DPS'] in sugeridos, f'a lista do comando mostra o slot livre ({sugeridos})')

finais = collections.Counter(re.findall(r'Evento #(\d+) finalizado por', ' '.join(textos([ch['corpo'] for ch in chamadas]))))
checar(finais and set(finais.values()) == {1}, f'clique duplo em Finalizar encerra o evento uma vez só ({dict(finais)})')
checar(len(tickets[0]) == len(tickets[1]) == 1 and tickets[0] != tickets[1],
       f'canal de ticket apagado à mão: a pessoa consegue abrir outro ({[len(t) for t in tickets]}, {"outro canal" if tickets[0] != tickets[1] else "o mesmo"})')

copias = {ch['pedido'].split('/')[2] for ch in chamadas for a in ch['arquivos'] if a.startswith('xnomercy-backup') and ch['pedido'].startswith('POST /channels/')}
checar(copias == {CANAIS['cofre']['id']}, f'a cópia do banco foi só para o canal que a guild não vê ({len(copias)} canal(is))')
for nome, tarefa in (('o relatório da semana', 'WeeklyReportCog.weekly_report_task'), ('a cobrança semanal de energia', 'EnergyNotifications.weekly_check')):
    saiu = [p['passo'] for p in achar('tarefa ' + tarefa) if p['chamadas']]
    checar(len(saiu) == 1, f'{nome} saiu uma vez só, mesmo com a tarefa passando de novo ({saiu})')

print('\nOK: o bot inteiro respondeu, sem erro e com a prata certa' if not falhas else f'\nFALHOU: {falhas}')
sys.exit(1 if falhas else 0)
