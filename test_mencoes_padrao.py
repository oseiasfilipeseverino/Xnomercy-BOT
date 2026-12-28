"""O bot nunca pinga @everyone/cargo por padrão (revisão de 29/10, B-21).

Respostas que repetem texto de terceiros (título de evento, apelido) não
passavam allowed_mentions: um apelido "@everyone" pingava o servidor. Agora o
padrão do bot bloqueia @everyone/@here e cargo; só o post do evento libera,
explicitamente, o ping escolhido no site.

Confere o padrão no objeto de verdade e o que o discord.py manda à API num
send sem allowed_mentions. Uso:  python test_mencoes_padrao.py
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import discord
import main
from discord_utils import mencoes_do_ping

padrao = main.bot.allowed_mentions
checar(padrao is not None, 'o bot tem um padrão de menções')
if padrao is not None:
    # o que vai no JSON de um send sem allowed_mentions (discord.py usa o padrão do bot)
    enviado = padrao.to_dict()
    checar('everyone' not in enviado.get('parse', []), f'@everyone/@here bloqueado ({enviado})')
    checar('roles' not in enviado.get('parse', []), 'ping de cargo bloqueado')
    checar('users' in enviado.get('parse', []), 'menção de pessoa continua valendo')
    # o post do evento passa o próprio allowed_mentions: ele vence o padrão
    final = padrao.merge(mencoes_do_ping('everyone')).to_dict()
    checar('everyone' in final.get('parse', []), f'evento com ping @everyone continua pingando ({final})')

# ── Título com menção no post do evento (SEG-17, revisão de dezembro) ────────────
# O allowed_mentions libera o TIPO de ping escolhido. Num evento com ping de cargo, um
# <@&outro cargo> no título pingava também; com @here, um @everyone no título chamava
# o servidor inteiro. Aqui roda o _post_event de verdade, com canal de mentira.
import asyncio
import re
import types

import database
import scheduled_events as se

TITULO = 'CTA @everyone @here <@&111111111111111111> <@222222222222222222>'


def postar(ping_type, ping_role_id=''):
    """Posta o evento e devolve (texto enviado, menções que o Discord acharia nele)."""
    enviados = []

    async def run_db(fn, *a):
        return 'posting' if fn.__name__ == 'guardar_post_do_evento' else None

    async def criar_topico(**k):
        async def send(*a, **k):
            pass
        return types.SimpleNamespace(id=9, send=send)

    async def enviar(content=None, embed=None, allowed_mentions=None):
        enviados.append(content)
        return types.SimpleNamespace(id=8, create_thread=criar_topico)
    cog = se.ScheduledEventsCog.__new__(se.ScheduledEventsCog)
    cog.bot = types.SimpleNamespace(get_channel=lambda i: types.SimpleNamespace(send=enviar))
    cog._tentativas, cog._estados_devidos, cog._emojis_armas = {}, {}, lambda: {}
    antes, database.run_db = database.run_db, run_db
    try:
        asyncio.run(cog._post_event({
            'id': 1, 'channel_id': '5', 'title': TITULO, 'description': '', 'slots': '[]', 'status': 'posting',
            'scheduled_time': '2026-12-22T21:00:00-03:00', 'ping_type': ping_type, 'ping_role_id': ping_role_id}))
    finally:
        database.run_db = antes
    texto = enviados[0] if enviados else ''
    return texto, re.findall(r'@everyone|@here|<@[!&]?\d{17,20}>', texto)


print('\n-- título com menção no post do evento')
for ping, cargo, esperado in (('role', '333333333333333333', ['<@&333333333333333333>']), ('here', '', ['@here']),
                              ('everyone', '', ['@everyone']), ('none', '', [])):
    texto, achadas = postar(ping, cargo)
    checar('CTA' in texto and achadas == esperado, f'ping "{ping}": só o ping escolhido vale ({achadas})')

print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('tudo ok')
