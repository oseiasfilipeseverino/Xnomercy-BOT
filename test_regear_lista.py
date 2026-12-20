"""A lista de compras do regear não pode virar rajada de edições (OPS-05, revisão de dezembro).

Em 14/12 a staff marcou vários regears como pagos no site: cada pedido redesenhava a
lista inteira, editando a mesma mensagem (com mais de 1 hora). O Discord limita essas
edições (erro 30046), o discord.py tentava de novo e o laço dos pagos ficava parado:
DM, ticket e log dos pedidos seguintes atrasavam, e a lista ficava velha.

Agora: pedir_lista junta os pedidos de redesenho numa edição só; o laço dos pagos
redesenha uma vez, no fim; a edição não lê a mensagem antes (get_partial_message); e
se o Discord recusar com 30046, a lista é postada de novo.

Discord e banco de mentira. Uso:  python test_regear_lista.py
"""
import asyncio
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from discord.ext import tasks
tasks.Loop.start = lambda self, *a, **k: None      # nenhum laço de verdade roda

import discord
import database
import regear as R
import tickets

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


CHAMADAS = []


class Msg:
    def __init__(self, canal, mid):
        self.canal, self.id = canal, mid

    async def edit(self, **kw):
        if self.canal.erro_edicao is not None:
            raise self.canal.erro_edicao
        CHAMADAS.append(('PATCH', self.canal.id, self.id))
        return self

    async def delete(self):
        CHAMADAS.append(('DELETE', self.canal.id, self.id))


class Canal:
    def __init__(self, cid, guild, nome='lista', demora=0.0):
        self.id, self.guild, self.name, self.mention = cid, guild, nome, f'#{nome}'
        self.erro_edicao, self.demora = None, demora

    async def fetch_message(self, mid):
        CHAMADAS.append(('GET', self.id, mid))
        return Msg(self, mid)

    def get_partial_message(self, mid):
        return Msg(self, mid)

    async def send(self, *a, **kw):
        await asyncio.sleep(self.demora)
        CHAMADAS.append(('POST', self.id))
        return Msg(self, 999)


class Guild:
    def __init__(self):
        self.id, self.canais = 1, {}

    def get_channel(self, cid):
        return self.canais.get(cid)

    def get_member(self, uid):
        return None


G = Guild()
LISTA = Canal(500, G)
G.canais[500] = LISTA
CFG = {}


async def run_db(fn, *a, **k):
    return fn(*a, **k)

database.run_db = run_db
database.get_config = lambda k, estrito=False: CFG.get(k, '')
database.set_config = lambda k, v: CFG.__setitem__(k, v)
R.resolver_digitados = lambda: (0, [])
R.linhas_aprovadas = lambda: []
R.ESPERA_LISTA = 0.05


async def nada(*a, **k):
    return None

R.log_channel = nada
R.atualizar_carrinho = nada
tickets.arquivar_ticket = nada


def edicoes_da_lista():
    return [c for c in CHAMADAS if c[0] == 'PATCH' and c[1] == 500]


def http(status, codigo, texto):
    return discord.HTTPException(types.SimpleNamespace(status=status, reason=texto), {'code': codigo, 'message': texto})


def reset():
    CHAMADAS.clear()
    CFG.clear()
    CFG[R.LISTA_KEY] = '500:777'
    LISTA.erro_edicao = None


async def esperar_lista():
    await asyncio.sleep(R.ESPERA_LISTA * 6)


async def main():
    pedir = getattr(R, 'pedir_lista', None)
    checar(pedir is not None, 'existe pedir_lista, que junta os pedidos de redesenho')

    print('\n-- rajada: 10 pedidos de redesenho seguidos')
    reset()
    if pedir:
        for _ in range(10):
            pedir(G)
        await esperar_lista()
    checar(len(edicoes_da_lista()) == 1, f'uma edição só ({len(edicoes_da_lista())})')

    print('\n-- a edição não lê a mensagem antes')
    reset()
    await R.atualizar_lista(G)
    checar(len(edicoes_da_lista()) == 1 and not any(c[0] == 'GET' for c in CHAMADAS),
           f'edita direto, sem buscar a mensagem ({CHAMADAS})')

    print('\n-- pedido que chega no meio do redesenho')
    reset()
    if pedir:
        vez = []

        def linhas_e_pede_de_novo():
            if not vez:
                vez.append(1)
                pedir(G)            # a staff pagou outro enquanto a lista era lida
            return []
        R.linhas_aprovadas = linhas_e_pede_de_novo
        pedir(G)
        await esperar_lista()
        await esperar_lista()
        R.linhas_aprovadas = lambda: []
    checar(len(edicoes_da_lista()) == 2, f'ganha outro redesenho, para a lista não ficar velha ({len(edicoes_da_lista())})')

    print('\n-- Discord recusa com 30046 (edições demais em mensagem antiga)')
    reset()
    LISTA.erro_edicao = http(429, 30046, 'Maximum number of edits to messages older than 1 hour reached.')
    await R.atualizar_lista(G)
    checar(('POST', 500) in CHAMADAS and CFG.get(R.LISTA_KEY) == '500:999',
           f'posta a lista de novo e passa a editar a nova ({CHAMADAS}, {CFG.get(R.LISTA_KEY)})')
    checar(('DELETE', 500, 777) in CHAMADAS, 'e apaga a velha, para não ficarem duas')

    print('\n-- mensagem da lista apagada (como já era)')
    reset()
    LISTA.erro_edicao = discord.NotFound(types.SimpleNamespace(status=404, reason='Not Found'),
                                         {'code': 10008, 'message': 'Unknown Message'})
    await R.atualizar_lista(G)
    checar(('POST', 500) in CHAMADAS and CFG.get(R.LISTA_KEY) == '500:999', 'posta outra')

    print('\n-- laço dos pagos no site: 5 pagos numa volta')
    reset()
    CFG[R.EDITADO_KEY] = 'x'
    lote = []
    for i in range(5):
        cid = 1000 + i
        G.canais[cid] = Canal(cid, G, f'ticket{i}', demora=0.03)    # cada aviso leva um tempo
        lote.append({'id': i + 1, 'channel_id': str(cid), 'discord_id': str(9000 + i),
                     'username': f'p{i}', 'pago_por': 'staff'})
    R.concluir_pagos_pelo_site = lambda: list(lote)
    R.pedidos_em_aberto = lambda: []

    class Bot:
        guilds = [G]

        def get_channel(self, cid):
            return G.canais.get(cid)

    cog = R.RegearCog.__new__(R.RegearCog)
    cog.bot, cog._editado_visto, cog._ja_logados = Bot(), 'x', set()
    cog.pagos_no_site._current_loop = 1           # volta comum, não a do boot
    await R.RegearCog.pagos_no_site.coro(cog)
    durante = len(edicoes_da_lista())
    await esperar_lista()
    avisos = [n for n, c in enumerate(CHAMADAS) if c[0] == 'POST' and c[1] >= 1000]
    lista = [n for n, c in enumerate(CHAMADAS) if c[0] == 'PATCH' and c[1] == 500]
    checar(len(avisos) == 5, f'os 5 pagos foram avisados ({len(avisos)})')
    checar(len(lista) == 1, f'a lista é redesenhada uma vez só ({len(lista)})')
    checar(lista and avisos and lista[0] > max(avisos), 'no fim da volta, depois de todos os avisos')
    checar(durante == 0, 'e à parte: a volta dos pagos não fica esperando a edição da lista')


asyncio.run(main())
if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: a lista de compras não vira rajada de edições')
