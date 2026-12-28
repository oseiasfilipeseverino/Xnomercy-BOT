"""Só rebaixa com a lista da API inteira, seja a saída grande ou pequena.

Em 06/10 a lideranca tirou ~90 da guild de uma vez. O auto-purge abortou todo
ciclo depois disso ("56 de 138 membros seriam rebaixados de uma vez — parece
falha da API"), porque a trava de 30% nao tinha como diferenciar limpeza real
de resposta parcial. A API respondia 101 nomes pra uma guild de 97 membros
oficiais: a lista estava inteira. Passou a conferir a contagem oficial
(/guilds/{id}): lista do tamanho dela => saida real; lista menor => falha da API.

Só que a conferência rodava apenas acima dos 30%. Uma lista faltando 20% dos
nomes, duas vezes seguidas, rebaixava esses 20% (BUG-E3, revisão de dezembro).
Agora vale para qualquer rebaixamento, e falta em lista incompleta nem conta.

Executa o ciclo de verdade (purge_check_task) com Discord, banco e API de
mentira, e a decisão separada (decidir_purge). Uso:  python test_purge_massa.py
"""
import asyncio
import pathlib
import random
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import auto_purge as ap
import database

MEMBRO = types.SimpleNamespace(name='Membro')
AMIGO = types.SimpleNamespace(name='Amigo')


class Pessoa:
    def __init__(self, i, nome):
        self.id = 1000 + i
        self.nick = f'[NM] {nome}'
        self.display_name = self.nick
        self.mention = f'<@{self.id}>'
        self.bot = False
        self.roles = [MEMBRO]

    async def remove_roles(self, role, **kw):
        self.roles.remove(role)

    async def add_roles(self, role, **kw):
        self.roles.append(role)

    async def edit(self, nick=None, **kw):
        self.nick = nick


def rodar(na_guild, sairam, oficial, ciclos=1, segundas=()):
    """Roda ciclos seguidos. `segundas`: o que a 2a busca (confirmacao ao vivo) de cada ciclo
    devolve; sem ela, o mesmo que a 1a. Devolve (rebaixados, chamadas a contagem oficial,
    faltas contadas, avisos)."""
    pessoas = [Pessoa(i, n) for i, n in enumerate(na_guild + sairam)]
    guild = types.SimpleNamespace(roles=[MEMBRO, AMIGO], members=pessoas,
                                  get_channel=lambda cid: None)
    respostas, contagens, avisos, faltas = [], [], [], {}
    cog = ap.AutoPurgeCog.__new__(ap.AutoPurgeCog)
    cog._get_guild = lambda: guild
    cog._get_albion_guild_id = lambda: 'g'
    cog._get_guild_members_albion = lambda gid: {n.lower(): n for n in respostas.pop(0)}
    cog._get_contagem_oficial = lambda gid: contagens.append(1) or oficial

    def somar(did, nick):
        faltas[did] = faltas.get(did, 1 if ciclos == 1 else 0) + 1     # 1 ciclo: já faltou no anterior
        return faltas[did]

    async def run_db(fn, *a, **kw):
        return {'purge_strike_add': somar, 'purge_strike_clear': lambda did: faltas.pop(did, None),
                'vincular_quem_falta': lambda *x: 0, 'personagens_vinculados': dict,
                'get_config': lambda *x: None}[fn.__name__](*a)

    async def alertar(guild, titulo, texto):
        avisos.append(texto)
    orig, orig_alerta = database.run_db, ap.alertar_financeiro
    database.run_db, ap.alertar_financeiro = run_db, alertar
    try:
        for i in range(ciclos):
            respostas[:] = [na_guild, segundas[i] if i < len(segundas) else na_guild]
            asyncio.run(ap.AutoPurgeCog.purge_check_task.coro(cog))
    finally:
        database.run_db, ap.alertar_financeiro = orig, orig_alerta
    rebaixados = sorted(p.nick for p in pessoas if MEMBRO not in p.roles)
    return rebaixados, len(contagens), faltas, avisos


FICAM = [f'Fica{i:02d}' for i in range(10)]
SAEM = [f'Saiu{i:02d}' for i in range(6)]        # 6 de 16 = 37%, acima dos 30%

print('\n-- limpeza grande de verdade (lista bate com a contagem oficial)')
r, n, _, _ = rodar(FICAM, SAEM, oficial=10)
checar(r == [f'[AMG] {s}' for s in SAEM], f'os 6 que sairam sao rebaixados ({len(r)})')
checar(n == 1, 'confere a contagem oficial uma vez')
r, n, _, _ = rodar(FICAM, SAEM, oficial=12)
checar(len(r) == 6, 'contagem oficial 2 acima da lista ainda e\' lista inteira (folga de 3)')

print('\n-- resposta pela metade da API continua barrada')
r, n, _, _ = rodar(FICAM, SAEM, oficial=16)
checar(r == [], f'lista de 10 pra guild de 16: aborta, ninguem perde cargo ({r})')
r, n, _, _ = rodar(FICAM, SAEM, oficial=None)
checar(r == [], 'contagem oficial indisponivel: aborta (como antes)')

print('\n-- saída pequena também confere a contagem (BUG-E3)')
MUITOS = FICAM + [f'Mais{i:02d}' for i in range(14)]      # 24 ficam, 6 somem: 20%, abaixo dos 30%
r, n, faltas, avisos = rodar(MUITOS, SAEM, oficial=30, ciclos=3)
checar(r == [], f'lista faltando 20%, três vezes seguidas: ninguém perde o cargo ({r})')
checar(faltas == {}, f'e falta em lista incompleta não conta ({faltas})')
checar(len(avisos) == 1 and '24' in avisos[0] and '30' in avisos[0],
       f'na 3ª vez seguida a liderança fica sabendo, com os dois números ({avisos})')
r, n, _, _ = rodar(MUITOS, SAEM[:2], oficial=None)
checar(r == [], f'sem a contagem oficial, nem saída pequena rebaixa ({r})')
r, n, _, _ = rodar(MUITOS, SAEM[:2], oficial=24, ciclos=2)
checar(len(r) == 2, f'2 que saíram de verdade são rebaixados na 2ª falta ({r})')
r, n, _, avisos = rodar(MUITOS, [], oficial=None, ciclos=3)
checar(n == 0 and not avisos, 'ninguém faltou: nem precisa da contagem, e não reclama')

print('\n-- a confirmacao ao vivo continua valendo na limpeza grande')
r, n, _, _ = rodar(FICAM, SAEM, oficial=10, segundas=[FICAM + ['Saiu03']])
checar(len(r) == 5 and '[AMG] Saiu03' not in r, 'quem reaparece na 2a busca nao e\' rebaixado')
r, n, _, _ = rodar(MUITOS, SAEM[:2], oficial=24, segundas=[MUITOS[:15]])
checar(r == [], f'confirmação com 15 nomes pra guild de 24 não confirma nada: ninguém sai ({r})')
r, _, faltas, _ = rodar(MUITOS, SAEM[:2], oficial=24, segundas=[MUITOS[:15] + SAEM[:1]])
checar(r == [] and faltas == {'1025': 2},
       f'mas quem reaparece nela não ganha falta: apareceu, apareceu ({faltas})')
# Já na 1ª falta: quem some só de uma das duas buscas não sumiu. Sem isso, o purge novo
# podia rebaixar um ciclo antes do antigo (visto comparando os dois em 12 mil sequências).
r, _, faltas, _ = rodar(MUITOS, SAEM[:2], oficial=24, ciclos=2, segundas=[MUITOS + SAEM[:1]])
checar(r == ['[AMG] Saiu01'] and faltas == {'1024': 1},          # quem cai tem a conta zerada (V3-14)
       f'a falta só conta para quem sumiu das duas buscas ({r}, {faltas})')

print('\n-- o caso real de 06/10')
checar(ap._lista_completa(101, 97), 'lista de 101 pra guild de 97: inteira')
checar(not ap._lista_completa(60, 97), 'lista de 60 pra guild de 97: pela metade')
checar(not ap._lista_completa(0, 97) and not ap._lista_completa(101, None),
       'lista vazia ou sem contagem: nao confia')

print('\n-- a decisão, sem Discord, banco nem API (QUA-02)')
if not hasattr(ap, 'decidir_purge'):
    checar(False, 'existe a decidir_purge')
else:
    LISTA = {n.lower(): n for n in MUITOS}
    GENTE = [(i, [n], True) for i, n in enumerate(MUITOS + SAEM)]
    SUMIDOS = [i for i, n in enumerate(MUITOS + SAEM) if n in SAEM]
    DUAS = dict.fromkeys(SUMIDOS, 2)
    quem, por_que = ap.decidir_purge(LISTA, GENTE, DUAS, 30)
    checar(quem == [] and '24' in por_que and '30' in por_que, f'lista de 24 pra guild de 30: ninguém ({por_que!r})')
    checar(ap.decidir_purge(LISTA, GENTE, DUAS, 24) == (SUMIDOS, ''), 'lista inteira e 2 faltas: os 6')
    checar(ap.decidir_purge(LISTA, GENTE, dict.fromkeys(SUMIDOS, 1), 24) == ([], ''), 'uma falta só: ninguém ainda')
    checar(ap.decidir_purge(LISTA, GENTE, {}, 24) == ([], ''), 'sem falta contada: ninguém')
    checar(ap.decidir_purge(LISTA, [(1, ['Fica011'], True), (2, ['Nome 🏹', 'Nome'], False)], {1: 9, 2: 9}, 24)
           == ([], ''), 'apelido parecido ou que não dá pra conferir: nunca')

    # O auto-purge não pode passar a rebaixar mais gente do que antes. A regra antiga está
    # copiada aqui; em cenários sorteados, a nova só pode ser igual ou menor.
    def regra_antiga(lista, gente, faltas, total):
        fora = [i for i, cands, confiavel in gente
                if not any(c.lower() in lista for c in cands) and confiavel
                and not ap._parecido_na_guild(cands, lista, lista) and faltas.get(i, 0) >= 2]
        em_massa = gente and len(fora) > max(5, len(gente) * 0.30)
        return [] if em_massa and not ap._lista_completa(len(lista), total) else fora

    sorteio = random.Random(5)
    a_mais = diferentes = barrados = saidas = 0
    for _ in range(1500):
        nomes = [f'{sorteio.choice(("Ana", "Bia", "Caio", "Davi", "Eva"))}{sorteio.randrange(10 ** 6)}'
                 for _ in range(sorteio.randrange(5, 60))]
        lista = {n.lower(): n for n in nomes if sorteio.random() < sorteio.choice((0.5, 0.8, 0.97, 1))}
        gente = [(i, [n], sorteio.random() < 0.95) for i, n in enumerate(nomes)]
        faltas = {i: sorteio.randrange(4) for i in range(len(nomes))}
        total = sorteio.choice((None, len(nomes), len(lista), len(lista) + sorteio.randrange(6)))
        antes = regra_antiga(lista, gente, faltas, total)
        agora = ap.decidir_purge(lista, gente, faltas, total)[0]
        a_mais += not set(agora) <= set(antes)
        if ap._lista_completa(len(lista), total):
            diferentes += agora != antes
            saidas += bool(agora)
        else:
            barrados += bool(antes) and not agora
    checar(a_mais == 0, f'em 1500 cenários, nunca rebaixa alguém que a regra antiga não rebaixava ({a_mais})')
    checar(diferentes == 0 and saidas > 100, f'com a lista inteira, decide igual a antes ({diferentes} diferentes, {saidas} com saída)')
    checar(barrados > 100, f'e barra os casos de lista incompleta que passavam ({barrados})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: saída de verdade passa, resposta pela metade não')
