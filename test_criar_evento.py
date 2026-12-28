"""Botão "Criar Evento": quem não pode criar sabe antes de preencher o formulário.

Revisão de 28/12/2026 (V3-19): o formulário abria para qualquer pessoa, e a recusa só vinha
depois de escrever o nome do evento.
Aperta o botão e envia o formulário de verdade, com Discord de mentira.
Uso:  python test_criar_evento.py
"""
import asyncio
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import database
import events

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


class Interacao:
    def __init__(self, em_call):
        voz = types.SimpleNamespace(channel=types.SimpleNamespace(id=1)) if em_call else None
        self.user = types.SimpleNamespace(id=1, display_name='Ana', voice=voz)
        self.guild, self.response = types.SimpleNamespace(id=1), self
        self.formularios, self.ditas = [], []

    async def send_modal(self, modal):
        self.formularios.append(modal)

    async def send_message(self, texto, ephemeral=False):
        self.ditas.append((texto, ephemeral))


async def apertar(pode, em_call):
    events.can_manage_events = lambda u: pode
    it = Interacao(em_call)
    await events.CreateEventView().criar.callback(it)
    return it


async def tudo():
    it = await apertar(pode=False, em_call=True)
    checar(not it.formularios and it.ditas == [(events.SO_PUXADOR, True)], f'sem o cargo: recusa antes do formulário ({it.ditas})')
    it = await apertar(pode=True, em_call=False)
    checar(not it.formularios and len(it.ditas) == 1 and 'call de voz' in it.ditas[0][0] and it.ditas[0][1],
           f'fora de call: recusa antes do formulário ({it.ditas})')
    it = await apertar(pode=True, em_call=True)
    checar(len(it.formularios) == 1 and not it.ditas, f'com o cargo e em call: abre o formulário ({len(it.formularios)})')

    # A pessoa pode sair da call com o formulário aberto.
    banco = []

    async def run_db(fn, *a):
        banco.append(fn.__name__)
    database.run_db = run_db
    saiu = Interacao(em_call=False)
    await it.formularios[0].on_submit(saiu)
    checar(not banco and 'call de voz' in saiu.ditas[0][0], f'saiu da call com o formulário aberto: nada é criado ({banco}, {saiu.ditas})')


asyncio.run(tudo())
print()
if falhas:
    print(f'FALHOU: {len(falhas)}')
    sys.exit(1)
print('OK: criar evento recusa antes do formulário')
