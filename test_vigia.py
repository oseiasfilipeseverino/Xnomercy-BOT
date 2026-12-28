"""Vigia do site e do banco: 1 DM quando cai (3 falhas seguidas), 1 quando volta, sem spam.

O banco entrou em 28/12 (V3-22): o vigia só abria o /login, que responde sem banco. Em 22/12
saldo, eventos e regear falharam por uma hora e ninguém soube.

Executa conferir_site e conferir_banco com o site e o banco de mentira. Uso:  python test_vigia.py
"""
import asyncio
import contextlib
import io
import pathlib
import sys

import types

import requests

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import vigia

respostas = []
responde_de_verdade = vigia.site_responde
vigia.site_responde = lambda url=None: respostas.pop(0)
cog = vigia.Vigia.__new__(vigia.Vigia)
cog.fora = {}
dms = []


async def dm(texto):
    dms.append(texto)
    return True
cog._dm_dono = dm


async def rodar(seq):
    respostas.extend(seq)
    for _ in seq:
        await cog.conferir_site()

asyncio.run(rodar([None, 'ConnectTimeout', 'HTTP 502']))
checar(dms == [], f'2 falhas ainda nao avisam (deploy/oscilacao) ({dms})')
asyncio.run(rodar(['HTTP 502']))
checar(len(dms) == 1 and 'caiu' in dms[0] and 'HTTP 502' in dms[0], f'3a falha seguida: 1 DM de queda ({dms})')
checar('confira' in dms[0].lower(), f'a DM de queda diz o que fazer ({dms[0]!r})')
asyncio.run(rodar(['HTTP 502', 'ConnectTimeout']))
checar(len(dms) == 1, f'continua fora: nao repete a DM ({len(dms)})')
asyncio.run(rodar([None]))
checar(len(dms) == 2 and 'voltou' in dms[1], f'voltou: 1 DM avisando ({dms[-1:]})')
asyncio.run(rodar([None, 'HTTP 502', None]))
checar(len(dms) == 2, f'oscilacao de 1 minuto nao gera DM ({len(dms)})')

# O banco: o bot já escreve nele a cada minuto.
print('\n-- banco')
dms.clear()
batidas, demora, relogio = [], [0], [1000.0]


def bater(servico):
    relogio[0] += demora[0]
    r = batidas.pop(0)
    if isinstance(r, Exception):
        raise r
    return r


async def run_db(fn, *a):
    return fn(*a)
vigia.database.vigia_bater, vigia.database.run_db = bater, run_db
vigia.time = types.SimpleNamespace(time=lambda: relogio[0], monotonic=lambda: relogio[0])


async def minutos(seq, segundos=0):
    demora[0] = segundos
    batidas.extend(seq)
    for _ in seq:
        relogio[0] += 60
        await cog.conferir_banco()

asyncio.run(minutos([True, False, False, True]))
checar(dms == [], f'2 falhas do banco não avisam ({dms})')
asyncio.run(minutos([False, False, False, False, False]))
checar(len(dms) == 1 and 'banco' in dms[0] and 'aldo' in dms[0] and 'Confira' in dms[0],
       f'3 seguidas: 1 DM, com o que para de funcionar e onde olhar ({dms})')
asyncio.run(minutos([True, True]))
checar(len(dms) == 2 and 'voltou' in dms[1] and '5 min' in dms[1], f'voltou: 1 DM, com o tempo fora ({dms[1:]})')
dms.clear()
asyncio.run(minutos([True] * 4, segundos=20))
checar(len(dms) == 1 and '20 s' in dms[0], f'banco lento demais também avisa ({dms})')
asyncio.run(minutos([True]))
dms.clear()
asyncio.run(minutos([RuntimeError('fila cheia')] * 3))
checar(len(dms) == 1, f'erro inesperado conta como falha e não para o vigia ({dms})')
asyncio.run(minutos([True]))
dms.clear()


async def sem_discord(texto):
    return False
cog._dm_dono = sem_discord
asyncio.run(minutos([False] * 4))
cog._dm_dono = dm
asyncio.run(minutos([False]))
checar(len(dms) == 1, f'DM que não saiu é tentada no minuto seguinte ({dms})')
asyncio.run(minutos([True]))


async def um_minuto():
    async def nada(): feito.append('site')
    async def banco(): feito.append('banco')
    cog.conferir_site, cog.conferir_banco = nada, banco
    await vigia.Vigia.minuto.coro(cog)
feito = []
asyncio.run(um_minuto())
checar(sorted(feito) == ['banco', 'site'], f'a tarefa de minuto em minuto confere os dois ({feito})')

# UX-9: a DM trazia o nome do erro do Python ("ConnectTimeout") e nada sobre o que fazer.
for erro, motivo in ((requests.ConnectTimeout('HTTPSConnectionPool boom 42'), 'não respondeu'),
                     (requests.ConnectionError('HTTPSConnectionPool boom 42'), 'não consegui conectar')):
    def cair(*a, erro=erro, **kw):
        raise erro
    antes, requests.get = requests.get, cair
    try:
        with contextlib.redirect_stderr(io.StringIO()) as log:
            dito = responde_de_verdade()
    finally:
        requests.get = antes
    checar(motivo in dito and type(erro).__name__ not in dito, f'{type(erro).__name__}: motivo em português ({dito!r})')
    checar('boom 42' in log.getvalue(), f'e o erro técnico no log de erros ({log.getvalue()!r})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: vigia do site e do banco')
