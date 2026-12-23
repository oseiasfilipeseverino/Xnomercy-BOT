"""/mover_todos: movia um por vez e travava com muita gente.

Teste da estrategia, sem Discord: simula o move_to com latencia e conta quanto
tempo leva sequencial x em paralelo com freio, e confere que quem falha e'
reportado pelo nome (nao so contado).
"""
import asyncio
import time

falhas_teste = []


def checar(c, l):
    print(('  ok    ' if c else '  FALHA ') + l)
    if not c:
        falhas_teste.append(l)


class MembroFalso:
    """move_to leva 120ms, como uma chamada real ao Discord."""

    def __init__(self, nome, quebra=False):
        self.display_name = nome
        self.quebra = quebra

    async def move_to(self, destino):
        await asyncio.sleep(0.12)
        if self.quebra:
            raise RuntimeError('saiu da call')


async def mover_todos(members, paralelas=5):
    freio = asyncio.Semaphore(paralelas)
    falhas = []

    async def mover(m):
        async with freio:
            try:
                await m.move_to(None)
                return True
            except Exception as e:
                falhas.append((m.display_name, repr(e)[:60]))
                return False

    res = await asyncio.gather(*(mover(m) for m in members))
    return sum(res), falhas


async def principal():
    trinta = [MembroFalso(f'Player{i:02d}') for i in range(30)]

    t = time.perf_counter()
    movidos, falhas = await mover_todos(trinta, paralelas=1)      # como era antes
    sequencial = time.perf_counter() - t

    t = time.perf_counter()
    movidos, falhas = await mover_todos(trinta, paralelas=5)      # como ficou
    paralelo = time.perf_counter() - t

    print(f'   30 players: {sequencial:.1f}s um a um  ->  {paralelo:.1f}s de 5 em 5')
    checar(movidos == 30, f'todos os 30 movidos (moveu {movidos})')
    checar(paralelo < sequencial / 3, 'em paralelo tem que ser bem mais rapido')

    # quem falha precisa aparecer PELO NOME — so a contagem obriga a conferir a
    # call na mao pra descobrir quem ficou pra tras
    misto = [MembroFalso('Ok1'), MembroFalso('Saiu1', quebra=True),
             MembroFalso('Ok2'), MembroFalso('Saiu2', quebra=True)]
    movidos, falhas = await mover_todos(misto)
    checar(movidos == 2, f'conta so os que passaram (contou {movidos})')
    nomes = {n for n, _ in falhas}
    checar(nomes == {'Saiu1', 'Saiu2'}, f'nomeia quem falhou (nomeou {nomes})')

asyncio.run(principal())


# ── SEG-13: o bot só move quem a pessoa poderia mover com a mão ──────────────
# O comando conferia o cargo de staff e parava aí: quem não entra num canal privado
# usava o bot para tirar todo mundo de lá, ou levar todo mundo para lá. Aqui roda o
# comando de verdade.
import contextlib
import io
import types

import bank
import permissions


class Canal:
    """O discord.py já devolve move_members=False em canal que a pessoa não vê ou não entra."""

    def __init__(self, nome, pode, gente=()):
        self.name, self.pode, self.members = nome, pode, list(gente)

    def permissions_for(self, membro):
        return types.SimpleNamespace(move_members=self.pode)


def usar(origem_pode, destino_pode, gente=2, saiu=()):
    """Roda o /mover_todos. Devolve (quantos foram movidos, o que a pessoa leu)."""
    movidos, lido = [], []

    def pessoa(nome):
        async def mover(destino):
            if nome in saiu:
                raise RuntimeError('Target user is not connected to voice.')
            movidos.append(destino.name)
        return types.SimpleNamespace(display_name=nome, move_to=mover)

    async def enviar(texto, **kw):
        lido.append(texto)

        async def editar(content):
            lido.append(content)
        return types.SimpleNamespace(edit=editar)

    async def nada(*a, **kw):
        pass
    pessoas = [pessoa(f'Fulano{i}') for i in range(gente)]
    interacao = types.SimpleNamespace(
        user=types.SimpleNamespace(display_name='Ana', roles=[]), guild=None,
        response=types.SimpleNamespace(send_message=enviar, defer=nada),
        followup=types.SimpleNamespace(send=enviar))
    antes = permissions.has_permission, bank._log
    permissions.has_permission, bank._log = (lambda m, p: True), nada
    try:
        asyncio.run(bank.BankCog.mover_todos.callback(
            bank.BankCog(None), interacao,
            Canal('Sala da liderança', origem_pode, pessoas), Canal('CTA', destino_pode)))
    finally:
        permissions.has_permission, bank._log = antes
    return len(movidos), ' '.join(lido)


print('\nSEG-13: precisa poder mover nos dois canais')
movidos, lido = usar(True, True)
checar(movidos == 2 and '2 player(s)' in lido, f'pode nos dois: move normalmente ({movidos}, {lido!r})')
movidos, lido = usar(False, True)
checar(movidos == 0, f'não pode na origem: ninguém sai de lá ({movidos})')
checar('Mover membros' in lido and 'Sala da liderança' in lido and 'CTA' not in lido,
       f'e a resposta diz qual permissão falta e em qual canal ({lido!r})')
movidos, lido = usar(True, False)
checar(movidos == 0 and 'CTA' in lido, f'não pode no destino: ninguém é levado para lá ({movidos}, {lido!r})')
movidos, lido = usar(False, True, gente=0)
checar('Nenhum' not in lido, f'canal que a pessoa não vê: o bot não conta se tem gente nele ({lido!r})')

print('\nquem não foi movido: nome para quem usou, motivo no log de erros (UX-9)')
with contextlib.redirect_stderr(io.StringIO()) as log:
    movidos, lido = usar(True, True, gente=3, saiu=('Fulano1',))
checar(movidos == 2 and '2 player(s)' in lido, f'a falha de um não interrompe os outros ({movidos}, {lido!r})')
checar('Fulano1' in lido and 'not connected' not in lido, f'a resposta diz quem ficou, sem o erro técnico ({lido!r})')
checar('Fulano1' in log.getvalue() and 'not connected' in log.getvalue(),
       f'o motivo sai no log de erros ({log.getvalue()!r})')

print('\n' + ('OK: /mover_todos' if not falhas_teste else f'FALHOU: {len(falhas_teste)}'))
raise SystemExit(1 if falhas_teste else 0)
