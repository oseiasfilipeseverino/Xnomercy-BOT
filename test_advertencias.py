"""/advertencia manda DM SÓ para os nicks informados e conta as faltas.

Executa as callbacks dos comandos com Discord e banco de mentira.
Uso:  python test_advertencias.py
"""
import asyncio
import pathlib
import sys
import types
import datetime

sys.path.insert(0, str(pathlib.Path(__file__).parent))

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import discord
import database
import advertencias as AD

dms = {}          # display_name -> [textos]
banco = []        # [player]


class Pessoa:
    _id = 0

    def __init__(self, nick, bot=False, fechada=False):
        Pessoa._id += 1
        self.id, self.name, self.nick, self.display_name = Pessoa._id, nick.lower(), f'[NM] {nick}', f'[NM] {nick}'
        self.bot, self.fechada = bot, fechada

    async def send(self, texto, **kw):
        if self.fechada:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason='x'), 'fechada')
        dms.setdefault(self.display_name, []).append(texto)


membros = [Pessoa('gandiiii'), Pessoa('rooftile'), Pessoa('Rafaeldarkzz'),
           Pessoa('iMandin', fechada=True), Pessoa('KOBRA', bot=True)]


async def run_db(fn, *a, **kw):
    if fn is AD._registrar:
        banco.append(a[0])
        return sum(1 for p in banco if p.lower() == a[0].lower())
    if fn is AD._listar:
        alvo = a[0]
        cont = {}
        for p in banco:
            if alvo and p.lower() != alvo.lower():
                continue
            cont[p.lower()] = (p, cont.get(p.lower(), (p, 0))[1] + 1)
        return [(p, n, datetime.datetime(2026, 12, 3)) for p, n in cont.values()]
    if fn is AD._remover_ultima:
        for i in range(len(banco) - 1, -1, -1):
            if banco[i].lower() == a[0].lower():
                banco.pop(i)
                return sum(1 for p in banco if p.lower() == a[0].lower())
        return None
    if fn.__name__ == 'get_config':
        return ''
    raise AssertionError(fn.__name__)


class Resp:
    async def defer(self, **kw):
        pass


class Follow:
    def __init__(self):
        self.textos = []

    async def send(self, texto, **kw):
        self.textos.append(texto)


def interacao():
    return types.SimpleNamespace(response=Resp(), followup=Follow(),
                                 user=types.SimpleNamespace(display_name='gayzaoviadao'),
                                 guild=types.SimpleNamespace(members=membros, get_channel=lambda i: None))


async def sem_pausa(s):
    pass


database.run_db = run_db
AD.asyncio.sleep = sem_pausa
cog = AD.AdvertenciasCog(None)


def rodar(cmd, *a):
    it = interacao()
    asyncio.run(cmd.callback(cog, it, *a))
    return it.followup.textos[-1]


print('-- separar nicks')
checar(AD.separar_nicks('a, b  c\nd;A') == ['a', 'b', 'c', 'd'], 'virgula, espaco, quebra; sem repetir')

print('\n-- sem permissao')
AD.is_financial = lambda u: False
r = rodar(AD.AdvertenciasCog.advertencia, 'gandiiii', 'teste')
checar('Apenas' in r and not banco and not dms, 'nao grava nem manda nada')

print('\n-- 1a advertencia')
AD.is_financial = lambda u: True
r = rodar(AD.AdvertenciasCog.advertencia, 'gandiiii, rooftile iMandin Rafa Fantasma', 'Nao pingou no mass')
checar(set(dms) == {'[NM] gandiiii', '[NM] rooftile'}, f'DM so pra quem foi citado e tem DM aberta ({sorted(dms)})')
checar('[NM] Rafaeldarkzz' not in dms, '"Rafa" nao casa com Rafaeldarkzz (palavra inteira)')
checar('1ª ADVERTÊNCIA' in dms['[NM] gandiiii'][0] and '1 de 3' in dms['[NM] gandiiii'][0], 'DM diz 1a e 1 de 3')
checar('Nao pingou no mass' in dms['[NM] gandiiii'][0], 'DM leva o motivo')
checar('30 dias' in dms['[NM] gandiiii'][0], 'DM diz que cada advertencia vale 30 dias (regra de 11/12)')
checar(len(banco) == 5, 'grava os 5, ate quem nao recebeu')
checar('DM fechada (1): iMandin' in r, 'resumo aponta DM fechada')
checar('Não achei no Discord (2): Rafa (1/3), Fantasma (1/3)' in r, 'resumo aponta quem nao achou')

print('\n-- contagem sobe e avisa no limite')
rodar(AD.AdvertenciasCog.advertencia, 'GANDIIII', 'x')
r = rodar(AD.AdvertenciasCog.advertencia, 'gandiiii', 'y')
checar('3ª ADVERTÊNCIA' in dms['[NM] gandiiii'][-1], 'terceira DM diz 3a (ignora maiuscula)')
checar('24 horas' in dms['[NM] gandiiii'][-1] and 'HO' in dms['[NM] gandiiii'][-1],
       'terceira DM da 24 horas pra tirar os itens do HO (regra de 11/12)')
checar('Chegaram a 3 faltas: gandiiii (3/3)' in r, 'resumo avisa quem chegou a 3')

print('\n-- consultar e remover')
r = rodar(AD.AdvertenciasCog.advertencias, 'gandiiii')
checar('gandiiii: **3/3**' in r, f'consulta mostra 3/3 ({r!r})')
r = rodar(AD.AdvertenciasCog.advertencia_remover, 'gandiiii')
checar('Agora: 2/3' in r, 'remover tira so a ultima')
r = rodar(AD.AdvertenciasCog.advertencia_remover, 'ninguem')
checar('não tem advertência' in r, 'remover de quem nao tem avisa')

print('\n-- fila (pedido feito pelo Claude)')
fila = [(7, 'rooftile, Fantasma', 'Nao pingou no mass', 'gayzaoviadao (via Claude)')]
fechados = {}
_run_db_antigo = run_db


async def run_db_fila(fn, *a, **kw):
    if fn is AD._tirar_da_fila:
        return fila.pop(0) if fila else None
    if fn is AD._fechar_pedido:
        fechados[a[0]] = a[1]
        return None
    return await _run_db_antigo(fn, *a, **kw)


database.run_db = run_db_fila
guild_fake = types.SimpleNamespace(members=membros, get_channel=lambda i: None)
AD.config.get_home_guild = lambda bot: guild_fake
antes = len(dms.get('[NM] rooftile', []))
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog))
checar(len(dms['[NM] rooftile']) == antes + 1 and '2ª ADVERTÊNCIA' in dms['[NM] rooftile'][-1],
       'pedido da fila manda a DM (rooftile vai pra 2a)')
checar(7 in fechados and 'rooftile (2/3)' in fechados[7] and 'Fantasma (2/3)' in fechados[7],
       'grava o resumo de volta no pedido')
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog))
checar(len(dms['[NM] rooftile']) == antes + 1, 'fila vazia nao manda de novo')


def explode(*a, **k):
    raise RuntimeError('discord caiu')


fila.append((8, 'gandiiii', 'x', 'y'))
aplicar_ok = cog.aplicar
cog.aplicar = lambda *a, **k: explode()
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog))
cog.aplicar = aplicar_ok
checar(8 in fechados and 'Erro no meio do envio' in fechados[8], 'erro no envio fecha o pedido sem derrubar o loop')

# BUG-E1: a restauração do backup num banco novo precisa das duas tabelas logo ao
# ligar o bot; antes, "advertencias" só nascia na 1ª advertência dada.
print('\n-- ao ligar, o bot cria as duas tabelas')
ligou = []


async def run_db_ligar(fn, *a, **kw):
    ligou.append(fn.__name__)


async def run_db_fora(fn, *a, **kw):
    ligou.append(fn.__name__)
    raise RuntimeError('banco fora')


cog_novo = AD.AdvertenciasCog(None)
cog_novo.checar_fila = types.SimpleNamespace(start=lambda: ligou.append('fila ligada'))
database.run_db = run_db_ligar
asyncio.run(cog_novo.cog_load())
checar(ligou == ['_criar_tabelas', 'fila ligada'], f'cog_load cria as tabelas e liga a fila ({ligou})')
feitas = []
falso = types.SimpleNamespace(execute=lambda sql, *a: feitas.append(sql.split('(')[0].split()[-1]))
AD._criar_tabela(falso)
AD._criar_fila(falso)
checar(feitas == ['advertencias', 'advertencia_fila'], f'as duas tabelas ({feitas})')
ligou.clear()
database.run_db = run_db_fora
asyncio.run(cog_novo.cog_load())
checar(ligou == ['_criar_tabelas', 'fila ligada'], f'banco fora ao ligar: a fila liga mesmo assim ({ligou})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: advertencia vai so pra quem foi citado e conta as faltas')
