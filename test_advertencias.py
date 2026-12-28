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


membros = [Pessoa('anaaaa'), Pessoa('telhado'), Pessoa('Caioescurozz'),
           Pessoa('iDavi', fechada=True), Pessoa('KOBRA', bot=True)]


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
    if fn.__name__ == 'personagens_vinculados':     # todos registrados; sem vínculo: test_vinculo.py
        return {str(m.id): m.nick[len('[NM] '):] for m in membros}
    raise AssertionError(fn.__name__)


class Resp:
    async def defer(self, **kw):
        pass


class Follow:
    def __init__(self):
        self.textos, self.views = [], []

    async def send(self, texto, view=None, **kw):
        self.textos.append(texto)
        self.views.append(view)


def interacao():
    return types.SimpleNamespace(response=Resp(), followup=Follow(),
                                 user=types.SimpleNamespace(display_name='Lider'),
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
# O resumo do bot mostra "Ana (2/3), Bia (1/3)", e é dele que a liderança copia (BUG-E5).
colado = AD.separar_nicks('Ana (2/3), Bia(1/3), Caio (4/3)')
checar(colado == ['Ana', 'Bia', 'Caio'], f'"(2/3)" colado do resumo não vira nick ({colado})')

print('\n-- sem permissao')
AD.is_financial = lambda u: False
r = rodar(AD.AdvertenciasCog.advertencia, 'anaaaa', 'teste')
checar('Só Líder' in r and not banco and not dms, 'nao grava nem manda nada')

print('\n-- 1a advertencia')
AD.is_financial = lambda u: True
r = rodar(AD.AdvertenciasCog.advertencia, 'anaaaa, telhado iDavi Caio Fantasma', 'Nao pingou no mass')
checar(set(dms) == {'[NM] anaaaa', '[NM] telhado'}, f'DM so pra quem foi citado e tem DM aberta ({sorted(dms)})')
checar('[NM] Caioescurozz' not in dms, '"Caio" nao casa com Caioescurozz (palavra inteira)')
checar('1ª ADVERTÊNCIA' in dms['[NM] anaaaa'][0] and '1 de 3' in dms['[NM] anaaaa'][0], 'DM diz 1a e 1 de 3')
checar('Nao pingou no mass' in dms['[NM] anaaaa'][0], 'DM leva o motivo')
checar('30 dias' in dms['[NM] anaaaa'][0], 'DM diz que cada advertencia vale 30 dias (regra de 11/12)')
checar(len(banco) == 5, 'grava os 5, ate quem nao recebeu')
checar('DM fechada (1): iDavi' in r, 'resumo aponta DM fechada')
checar('Não achei no Discord (2): Caio (1/3), Fantasma (1/3)' in r, 'resumo aponta quem nao achou')

print('\n-- contagem sobe e avisa no limite')
rodar(AD.AdvertenciasCog.advertencia, 'ANAAAA', 'x')
r = rodar(AD.AdvertenciasCog.advertencia, 'anaaaa', 'y')
checar('3ª ADVERTÊNCIA' in dms['[NM] anaaaa'][-1] and '3 de 3' in dms['[NM] anaaaa'][-1],
       'terceira DM diz 3a (ignora maiuscula)')
checar('24 horas' in dms['[NM] anaaaa'][-1] and 'HO' in dms['[NM] anaaaa'][-1],
       'terceira DM da 24 horas pra tirar os itens do HO (regra de 11/12)')
checar('Chegaram a 3 faltas: anaaaa (3/3)' in r, 'resumo avisa quem chegou a 3')
quarta = AD.texto_dm(4, 'x')
checar('4 de 3' not in quarta.replace('*', ''), 'a DM nunca diz "4 de 3"')
checar('4** faltas' in quarta and 'limite é **3**' in quarta and '24 horas' in quarta,
       f'diz quantas faltas tem e qual é o limite ({quarta!r})')

print('\n-- erro de digitação no nick (BUG-E5)')
it = interacao()
antes = len(dms['[NM] telhado'])
asyncio.run(AD.AdvertenciasCog.advertencia.callback(cog, it, 'telhadoo', 'x'))
checar('telhadoo (1/3), pode ser [NM] telhado' in it.followup.textos[0],
       f'o resumo mostra o nome parecido ({it.followup.textos[0]!r})')
checar(it.followup.views[-1] is not None
       and [o.label for o in it.followup.views[-1].children[0].options] == ['[NM] telhado'],
       'e o comando pergunta se é essa pessoa')
checar(len(dms['[NM] telhado']) == antes, 'sem mandar DM antes da resposta')
checar(AD.achar_membro(membros, 'Fantasma', {}) == (None, []), 'nome que não parece com ninguém: não inventa')
dois = [Pessoa('Lobinho'), Pessoa('Lobinha')]
checar(AD.achar_membro(dois, 'Lobinhho', {str(dois[1].id): 'Lobinhos'})[1] == dois,
       'mais de um parecido: mostra todos, cada pessoa uma vez só')

print('\n-- consultar e remover')
r = rodar(AD.AdvertenciasCog.advertencias, 'anaaaa')
checar('anaaaa: **3/3**' in r, f'consulta mostra 3/3 ({r!r})')
r = rodar(AD.AdvertenciasCog.advertencia_remover, 'anaaaa')
checar('Agora: 2/3' in r, 'remover tira so a ultima')
r = rodar(AD.AdvertenciasCog.advertencia_remover, 'ninguem')
checar('não tem advertência' in r and '30 dias' in r, f'remover de quem nao tem avisa, e diz que vencida não conta ({r!r})')

print('\n-- fila (pedido feito pelo Claude)')
def nicks(texto):                 # como _tirar_da_fila devolve: {nick: id no Discord, se veio}
    return dict.fromkeys(AD.separar_nicks(texto), '')


fila = [(7, nicks('telhado, Fantasma'), 'Nao pingou no mass', 'Lider (via Claude)', [])]
fechados = {}
_run_db_antigo = run_db


async def run_db_fila(fn, *a, **kw):
    if fn is AD._criar_tabelas:
        return None
    if fn is AD._tirar_da_fila:
        return fila.pop(0) if fila else None
    if fn is AD._fechar_pedido:
        fechados[a[0]] = a[1]
        return None
    return await _run_db_antigo(fn, *a, **kw)


database.run_db = run_db_fila
guild_fake = types.SimpleNamespace(members=membros, get_channel=lambda i: None)
AD.config.get_home_guild = lambda bot: guild_fake
antes = len(dms.get('[NM] telhado', []))
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog))
checar(len(dms['[NM] telhado']) == antes + 1 and '2ª ADVERTÊNCIA' in dms['[NM] telhado'][-1],
       'pedido da fila manda a DM (telhado vai pra 2a)')
checar(7 in fechados and 'telhado (2/3)' in fechados[7] and 'Fantasma (2/3)' in fechados[7],
       'grava o resumo de volta no pedido')
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog))
checar(len(dms['[NM] telhado']) == antes + 1, 'fila vazia nao manda de novo')

# BUG-E6: o bot reiniciou no meio do pedido. O telhado já tinha sido gravado.
print('\n-- pedido retomado depois de um reinício')
antes, gravadas = len(dms['[NM] telhado']), len(banco)
fila.append((9, nicks('telhado, anaaaa'), 'Nao pingou no mass', 'Lider (via Claude)', ['Telhado']))
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog))
checar(len(dms['[NM] telhado']) == antes and banco[gravadas:] == ['anaaaa'],
       f'quem já tinha sido gravado não ganha outra falta nem outra DM ({banco[gravadas:]})')
checar('anaaaa (3/3)' in fechados.get(9, ''), 'o resto do pedido é feito')
checar('reiniciou' in fechados[9] and 'Telhado' in fechados[9], f'e o resumo conta o que aconteceu ({fechados[9]!r})')
fila.append((10, nicks('telhado'), 'Nao pingou no mass', 'Lider (via Claude)', ['telhado']))
gravadas = len(banco)
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog))
checar(len(banco) == gravadas and 'reiniciou' in fechados.get(10, '') and 'Registradas' not in fechados[10],
       f'se já estava tudo gravado, só fecha o pedido ({fechados.get(10)!r})')

# Na fila não tem quem responda "Quem é?": o resumo ensina a corrigir.
fila.append((11, nicks('telhadoo'), 'x', 'Lider (via Claude)', []))
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog))
checar('pode ser [NM] telhado' in fechados[11] and '/advertencia_remover' in fechados[11],
       f'nick em dúvida na fila: diz quem pode ser e como corrigir ({fechados[11]!r})')


def explode(*a, **k):
    raise RuntimeError('discord caiu')


fila.append((8, nicks('anaaaa'), 'x', 'y', []))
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
cog_novo = AD.AdvertenciasCog(None)
cog_novo.checar_fila = types.SimpleNamespace(start=lambda: ligou.append('fila ligada'))
database.run_db = run_db_fora
asyncio.run(cog_novo.cog_load())
checar(ligou == ['_criar_tabelas', 'fila ligada'], f'banco fora ao ligar: a fila liga mesmo assim ({ligou})')
ligou.clear()
database.run_db = run_db_ligar
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog_novo))
asyncio.run(AD.AdvertenciasCog.checar_fila.coro(cog_novo))
checar(ligou == ['_criar_tabelas', '_tirar_da_fila', '_tirar_da_fila'], f'e a fila cria as tabelas quando ele volta, uma vez ({ligou})')

# SEG-18: a ferramenta preferia a DATABASE_PUBLIC_URL. Se um dia o banco ganhasse
# porta pública, o pedido passaria pela internet sem ninguém ter escolhido isso.
print('\n-- a ferramenta da fila só fala com o banco pela rede interna')
import os
import advertencia_fila as FERRAMENTA


def para_onde(**ambiente):
    """O servidor que a ferramenta escolhe com estas variáveis, ou o que ela diz ao desistir."""
    hosts = []
    antes = {k: os.environ.pop(k, None) for k in ('DATABASE_URL', 'DATABASE_PUBLIC_URL')}
    conectar_ok = FERRAMENTA.pg8000.dbapi.connect
    FERRAMENTA.pg8000.dbapi.connect = lambda **k: hosts.append(k['host'])
    os.environ.update(ambiente)
    try:
        FERRAMENTA.conectar()
        return hosts[0]
    except SystemExit as e:
        return str(e)
    finally:
        FERRAMENTA.pg8000.dbapi.connect = conectar_ok
        for k, v in antes.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


interna, publica = 'postgres://u:s@interno.exemplo:5432/b', 'postgres://u:s@publico.exemplo:5432/b'
r = para_onde(DATABASE_URL=interna, DATABASE_PUBLIC_URL=publica)
checar(r == 'interno.exemplo', f'com as duas variáveis, usa a interna ({r!r})')
r = para_onde(DATABASE_PUBLIC_URL=publica)
checar('Sem DATABASE_URL' in r and 'container' in r, f'só com a pública, não conecta e diz onde rodar ({r!r})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: advertencia vai so pra quem foi citado e conta as faltas')
