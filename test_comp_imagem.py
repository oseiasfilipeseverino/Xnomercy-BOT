"""Imagem da composição no painel do evento e no tópico (23/12/2026).

O site grava em evento_imagem o id da imagem do template usado. O bot põe a
imagem no painel (embed do canal) e na primeira mensagem do tópico.
Executa _post_event e _update_embed_agora com Discord e banco de mentira.
Uso:  python test_comp_imagem.py
"""
import asyncio
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import database
import scheduled_events as se

IMAGENS = {5: 42}          # evento 5 tem imagem 42; o 6 não tem
CONFIG = {'site_url': 'https://xnomercy.com/'}
EVENTOS = {}


async def run_db(fn, *args):
    n = fn.__name__
    if n == 'get_evento_imagem_id':
        return IMAGENS.get(args[0])
    if n == 'get_config':
        return CONFIG.get(args[0])
    if n == 'get_scheduled_event':
        return dict(EVENTOS[args[0]]) if args[0] in EVENTOS else None
    if n == 'get_slot_assignments':
        return []
    if n == 'guardar_post_do_evento':
        return 'waiting' if len(args) > 2 else 'posting'
    return None

database.run_db = run_db


def evento(eid):
    return {'id': eid, 'title': 'RETOMAR TERRY!', 'channel_id': '1', 'slots': '[{"name":"MAÇA"}]',
            'scheduled_time': '2026-12-24T18:50', 'ping_type': 'none', 'ping_role_id': '',
            'message_id': '88'}


class Topico:
    id = 77

    def __init__(self):
        self.msgs = []

    async def send(self, content=None, **kw):
        self.msgs.append((content, kw.get('embed')))


class Msg:
    id = 88

    def __init__(self, content, embed):
        self.content, self.embed, self.topico = content, embed, Topico()

    async def create_thread(self, name, **kw):
        return self.topico

    async def edit(self, **kw):
        self.embed = kw.get('embed', self.embed)


class Canal:
    def __init__(self):
        self.enviadas = []

    async def send(self, content=None, embed=None, **kw):
        m = Msg(content, embed)
        self.enviadas.append(m)
        return m

    async def fetch_message(self, mid):
        return self.enviadas[-1]


def cog_com(canal):
    cog = se.ScheduledEventsCog.__new__(se.ScheduledEventsCog)
    cog.bot = types.SimpleNamespace(get_channel=lambda i: canal)
    cog._tentativas, cog._estados_devidos = {}, {}
    cog._paineis_sumidos = set()
    cog._emojis_armas = lambda: {}
    return cog


URL = 'https://xnomercy.com/api/comp-imagem/42'


async def rodar():
    print('\n-- evento com imagem')
    canal = Canal()
    await cog_com(canal)._post_event(evento(5))
    m = canal.enviadas[0]
    checar(m.embed.image.url == URL, f'painel com a imagem ({m.embed.image.url})')
    primeira = m.topico.msgs[0]
    checar(primeira[0] == se.INSTRUCTIONS, 'tópico começa com as instruções')
    checar(primeira[1] is not None and primeira[1].image.url == URL,
           'a imagem vai junto na 1ª mensagem do tópico')

    print('\n-- evento sem imagem: fica como antes')
    canal = Canal()
    await cog_com(canal)._post_event(evento(6))
    m = canal.enviadas[0]
    checar(not m.embed.image.url, 'painel sem imagem')
    checar(m.topico.msgs[0][1] is None, 'tópico só com as instruções')

    print('\n-- alguém entra numa vaga: o painel é redesenhado e a imagem continua')
    canal = Canal()
    cog = cog_com(canal)
    await cog._post_event(evento(5))
    EVENTOS[5] = evento(5)
    await cog._update_embed_agora(5)
    checar(canal.enviadas[-1].embed.image.url == URL, 'imagem continua no painel redesenhado')

    print('\n-- banco sem a tabela (site ainda não publicado): evento sai sem imagem')
    original = database.run_db

    async def quebra(fn, *a):
        if fn.__name__ == 'get_evento_imagem_id':
            raise RuntimeError('relation "evento_imagem" does not exist')
        return await original(fn, *a)
    database.run_db = quebra
    canal = Canal()
    await cog_com(canal)._post_event(evento(5))
    checar(len(canal.enviadas) == 1 and not canal.enviadas[0].embed.image.url,
           'falha ao buscar a imagem não impede o post')
    database.run_db = original


asyncio.run(rodar())
print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('tudo ok')
