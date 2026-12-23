"""Cache de permissoes — a consulta que rodava em TODO comando, antes do defer.

Sintoma que gerou isto: /saldos preso em "Enviando comando..." enquanto o
price_updater gravava 100 mil registros. has_permission consultava o Postgres a
cada chamada, na primeira linha do comando, antes de qualquer resposta ao
Discord — passando de 3s a interacao ja tinha morrido.
"""
import time
import database
import permissions

falhas = []


def checar(c, l):
    print(('  ok    ' if c else '  FALHA ') + l)
    if not c:
        falhas.append(l)


class Cargo:
    def __init__(self, nome):
        self.name = nome


class Membro:
    def __init__(self, *nomes):
        self.roles = [Cargo(n) for n in nomes]


_real = database.get_permission_roles
chamadas = {'n': 0}


def falso(perm):
    chamadas['n'] += 1
    return ['Lider', 'Vice Lider']


database.get_permission_roles = falso
permissions.invalidar()

checar(permissions.is_financial(Membro('Lider')) is True, 'lider tem permissao financeira')
checar(permissions.is_financial(Membro('Membro')) is False, 'membro comum nao tem')

n1 = chamadas['n']
for _ in range(200):
    permissions.is_financial(Membro('Lider'))
checar(chamadas['n'] == n1,
       f'200 checagens nao podem gerar consulta nova (geraram {chamadas["n"] - n1})')

# mudanca de permissao precisa valer NA HORA, nao quando o cache vencer
database.get_permission_roles = lambda p: ['Staff']
permissions.invalidar()
checar(permissions.is_financial(Membro('Lider')) is False, 'apos invalidar, o valor novo vale na hora')
checar(permissions.has_permission(Membro('Staff'), 'financial') is True, 'quem ganhou o cargo passa')


def quebrado(p):
    raise RuntimeError('banco fora do ar')


database.get_permission_roles = quebrado
permissions._cache['financial'] = (['Staff'], time.time() - 9999)   # vencido
checar(permissions.has_permission(Membro('Staff'), 'financial') is True,
       'banco fora do ar usa o ultimo valor conhecido (nao tranca a lideranca)')

permissions.invalidar()
checar(permissions.has_permission(Membro('Staff'), 'financial') is False,
       'sem valor conhecido e sem banco, nega (nao inventa acesso)')

# ── A falha REAL nao levanta excecao ──────────────────────────────────────────
# As duas checagens acima usam um get_permission_roles que LEVANTA. Elas passavam
# e nao cobriam nada: em producao o get_permission_roles trata a propria excecao,
# entao o caminho testado acima nunca acontecia. O que acontece de verdade e' ele
# VOLTAR sinalizando falha — e enquanto isso era um `[]`, "nao consegui ler"
# virava "ninguem pode", e o vazio ainda entrava no cache por 5 minutos. Um
# deadlock de um segundo trancava a lideranca fora de todo comando, com o banco
# ja de pe de novo.
# Antes de mais nada: a funcao REAL sinaliza falha como? Se ela voltar a
# devolver [], tudo abaixo continua passando (os testes trocam a funcao inteira)
# e o bug volta sem ninguem ver. Esta e' a checagem do contrato entre as duas
# camadas — e' exatamente ele que estava quebrado.
class _CursorRuim:
    def execute(self, *a, **k):
        raise Exception('deadlock detected (SQLSTATE 40P01)')

    def fetchall(self):
        return []


class _ConexaoOk:
    def cursor(self):
        return _CursorRuim()

    def commit(self):
        pass

    def rollback(self):
        pass


database.get_permission_roles = _real
_get_orig, _rel_orig = database.get_connection, database.release
database.get_connection, database.release = (lambda: _ConexaoOk()), (lambda c: None)
checar(database.get_permission_roles('financial') is None,
       'get_permission_roles devolve None (nao []) quando a CONSULTA falha')
database.get_connection, database.release = _get_orig, _rel_orig

database.get_permission_roles = lambda p: None      # o sinal de falha de hoje

permissions._cache['financial'] = (['Staff'], time.time() - 9999)   # vencido
checar(permissions.has_permission(Membro('Staff'), 'financial') is True,
       'falha SEM excecao tambem usa o ultimo valor conhecido')
checar(permissions._cache['financial'][0] == ['Staff'],
       'falha nao apaga nem sobrescreve o cache')

database.get_permission_roles = falso
chamadas['n'] = 0
checar(permissions.has_permission(Membro('Staff'), 'financial') is True and chamadas['n'] == 0,
       f'depois da falha o valor bom vale por mais 5 min, sem nova consulta a cada clique ({chamadas["n"]})')

# ── PERF-03 (revisao de dezembro): cache vencido nao pode segurar o bot ───────
# A leitura era feita no laco principal. Com o banco lento, cada clique parava o bot
# inteiro por ate 15s; e o erro nao renovava o relogio, entao todo clique tentava de
# novo. Agora responde com o que tem e rele em segundo plano.
import asyncio


async def com_banco_lento(resultado, no_meio=None):
    """Cache vencido e banco levando 0,4s. Devolve o que se viu em cada momento."""
    leituras, folgas = [], []

    def lento(perm):
        leituras.append(perm)
        time.sleep(0.4)
        if isinstance(resultado, Exception):
            raise resultado
        return resultado
    database.get_permission_roles = lento
    permissions._cache['financial'] = (['Staff'], time.time() - 9999)

    async def bater():
        # Se alguem segurar o laco, o intervalo entre duas batidas cresce.
        while True:
            antes = time.perf_counter()
            await asyncio.sleep(0.01)
            folgas.append(time.perf_counter() - antes)
    batida = asyncio.create_task(bater())
    await asyncio.sleep(0.03)
    durante = [permissions.has_permission(Membro('Staff'), 'financial') for _ in range(50)]
    await asyncio.sleep(0.05)
    if no_meio:
        no_meio()
    await asyncio.sleep(0.6)
    batida.cancel()
    return durante, max(folgas), leituras

print('\n-- cache vencido com o banco lento')
durante, folga, leituras = asyncio.run(com_banco_lento(['Lider']))
checar(all(durante), 'responde na hora com o valor que tinha')
checar(folga < 0.25, f'o bot nao para enquanto o banco responde (maior parada: {folga:.2f}s)')
checar(len(leituras) == 1, f'50 cliques, uma leitura so ({len(leituras)})')
checar(permissions._cache['financial'][0] == ['Lider'], 'quando o banco responde, a lista nova passa a valer')

for nome, resultado in (('devolve None', None), ('levanta erro', RuntimeError('banco fora'))):
    durante, folga, leituras = asyncio.run(com_banco_lento(resultado))
    database.get_permission_roles = falso
    chamadas['n'] = 0
    ainda = permissions.has_permission(Membro('Staff'), 'financial')
    checar(all(durante) and folga < 0.25 and len(leituras) == 1 and ainda and chamadas['n'] == 0,
           f'banco fora ({nome}): continua valendo o antigo e nao tenta de novo a cada clique '
           f'(parada {folga:.2f}s, {len(leituras)} leitura(s))')

# A lideranca muda a permissao enquanto a releitura esta no caminho: ela traz a lista
# de antes, e nao pode voltar para a memoria.
asyncio.run(com_banco_lento(['Staff', 'Cargo Tirado'], no_meio=permissions.invalidar))
checar('financial' not in permissions._cache, 'releitura que comecou antes da mudanca e descartada')
database.get_permission_roles = lambda p: ['Lider']
checar(permissions.has_permission(Membro('Cargo Tirado'), 'financial') is False, 'quem perdeu o cargo nao passa')

# E o oposto: permissao que de verdade nao tem cargo nenhum segue negando.
database.get_permission_roles = lambda p: []
permissions.invalidar()
checar(permissions.has_permission(Membro('Staff'), 'financial') is False,
       'lista vazia LEGITIMA continua negando (a correcao nao virou acesso livre)')

# aquecer() no boot nao pode gravar falha no cache: o on_ready roda logo depois
# do init_db, que e' o momento de maior disputa no banco.
database.get_permission_roles = lambda p: None
database.run_db = lambda fn, *a: asyncio.sleep(0, result=fn(*a))
permissions.invalidar()
asyncio.run(permissions.aquecer())
checar(not permissions._cache,
       'aquecer() com o banco ruim nao cacheia vazio (senao o bot nasce sem permissao)')

# quem altera permissao TEM que invalidar, senao a mudanca so vale em 5 min
src = open('welcome.py', encoding='utf-8').read()
checar('permissions.invalidar()' in src,
       'configurar_permissao precisa chamar permissions.invalidar()')
checar('permissions.aquecer()' in open('main.py', encoding='utf-8').read(),
       'on_ready precisa aquecer o cache (senao a 1a checagem ainda bloqueia)')

database.get_permission_roles = _real
print('\n' + ('OK: cache de permissoes' if not falhas else f'FALHOU: {len(falhas)}'))
raise SystemExit(1 if falhas else 0)
