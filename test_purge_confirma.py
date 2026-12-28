"""Nao rebaixa sem confirmar com a API na hora.

Pedido do Oseias em 06/09: "o auto purge pode rebaixar mas deve se confirmar se
estamos tendo contato direto com a api".

A decisao e' irreversivel pra quem esta do outro lado: perde cargo e nick. E' o
que faltava explicar dois casos de 17/08: duas pessoas batiam EXATAMENTE com o
nome na API e mesmo assim foram rebaixadas. A correcao de apelido divergente nao
explica as duas — resposta PARCIAL da API explica, e e' o unico caminho que
sobrou. A segunda busca fecha essa porta sem precisar provar qual foi.

Tres desfechos, e nenhum rebaixa na duvida:
    API nao responde   -> ninguem e rebaixado, a falta fica, proximo ciclo tenta
    resposta curta     -> idem
    pessoa reapareceu  -> tem a falta ZERADA

Ate' a revisao de dezembro este teste procurava trechos no codigo. Agora executa o
ciclo de verdade, com Discord, banco e API de mentira. Lista incompleta e saida em
massa: test_purge_massa.py. Emoji no apelido: test_purge_reaparece.py.

Uso:  python test_purge_confirma.py
"""
import asyncio
import contextlib
import io
import pathlib
import sys
import threading
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import auto_purge as ap
import database

MEMBRO, AMIGO = types.SimpleNamespace(name='Membro'), types.SimpleNamespace(name='Amigo')
GUILD = [f'Fica{i:02d}' for i in range(20)]


def ciclo(segunda):
    """Um ciclo com o Fulano fora da 1a busca, ja com uma falta do ciclo anterior.
    Devolve (o que aconteceu, em ordem; faltas; avisos no canal de logs; log; threads das buscas)."""
    ordem, avisos, faltas, threads = [], [], {'1': 1}, []

    async def tirar(papel, **kw): ordem.append('tirou o cargo')
    async def por(papel, **kw): ordem.append('pos Amigo')
    async def renomear(nick=None, **kw): ordem.append(nick)
    fulano = types.SimpleNamespace(id=1, nick='[NM] Fulano', display_name='[NM] Fulano', mention='<@1>',
                                   bot=False, roles=[MEMBRO], remove_roles=tirar, add_roles=por, edit=renomear)

    async def enviar(texto=None, embed=None, **kw): avisos.append(texto or embed.description)
    servidor = types.SimpleNamespace(roles=[MEMBRO, AMIGO], members=[fulano],
                                     get_channel=lambda cid: types.SimpleNamespace(send=enviar))
    respostas = [GUILD, segunda]

    def buscar(gid):
        ordem.append('busca')
        threads.append(threading.current_thread())
        r = respostas.pop(0)
        return None if r is None else {n.lower(): n for n in r}

    def somar(did, nome):
        faltas[did] = faltas.get(did, 0) + 1
        return faltas[did]

    async def run_db(fn, *a):
        return {'purge_strike_add': somar, 'purge_strike_clear': lambda did: faltas.pop(did, None),
                'vincular_quem_falta': lambda pares: 0, 'personagens_vinculados': dict, 'set_config': lambda *x: None, 
                'get_config': lambda *x: '77'}[fn.__name__](*a)
    cog = ap.AutoPurgeCog.__new__(ap.AutoPurgeCog)
    cog._get_guild = lambda: servidor
    cog._get_albion_guild_id = lambda: 'g'
    cog._get_guild_members_albion = buscar
    cog._get_contagem_oficial = lambda gid: 20
    original, database.run_db = database.run_db, run_db
    saida = io.StringIO()
    try:
        with contextlib.redirect_stdout(saida):
            asyncio.run(ap.AutoPurgeCog.purge_check_task.coro(cog))
    finally:
        database.run_db = original
    return ordem, faltas, avisos, saida.getvalue(), threads


print('\n-- quem saiu mesmo: so depois de buscar DE NOVO')
ordem, faltas, avisos, log, threads = ciclo(GUILD)
checar(ordem == ['busca', 'busca', 'pos Amigo', 'tirou o cargo', '[AMG] Fulano'],
       f'busca duas vezes e so entao mexe no cargo ({ordem})')
checar(all(t is not threading.main_thread() for t in threads),
       'as duas buscas correm fora do event loop — senao trava o bot')

print('\n-- API fora na confirmacao NAO rebaixa ninguem')
ordem, faltas, avisos, log, _ = ciclo(None)
checar(ordem == ['busca', 'busca'], f'API sem resposta: nenhum cargo mexido ({ordem})')
checar(faltas == {'1': 2}, f'a falta fica, pro proximo ciclo tentar de novo ({faltas})')
checar('ABORTADO na confirmacao' in log and any('não respondeu' in a for a in avisos),
       f'fica no log e avisa a lideranca ({avisos})')

print('\n-- resposta curta demais tambem nao confirma nada')
ordem, faltas, avisos, log, _ = ciclo(GUILD[:3])
checar(ordem == ['busca', 'busca'] and faltas == {'1': 2}, f'3 nomes numa guild de 20: idem ({ordem}, {faltas})')
checar(any('só 3 de 20 membros' in a for a in avisos), f'e diz o que a API respondeu ({avisos})')

print('\n-- quem REAPARECEU tem a falta zerada')
ordem, faltas, avisos, log, _ = ciclo(GUILD + ['Fulano'])
checar(ordem == ['busca', 'busca'], f'nao perde o cargo ({ordem})')
checar(faltas == {}, f'e a falta e ZERADA (senao a pessoa cai no proximo ciclo mesmo assim) ({faltas})')
# Se a 1a busca vem incompleta, isso precisa ficar registrado: e o unico jeito
# de saber com que frequencia a API responde pela metade.
checar('REAPARECEU' in log and any('Fulano' in a and 'reapareceram' in a for a in avisos),
       'e nao acontece em silencio: fica no log e no canal de logs')

if falhas:
    print(f'\nFALHOU: {len(falhas)}\n')
    for f in falhas:
        print(f'  - {f}')
    sys.exit(1)
print('\nOK: nao rebaixa sem confirmar com a API na hora')
