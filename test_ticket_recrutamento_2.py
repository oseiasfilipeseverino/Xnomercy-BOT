"""Ticket de recrutamento manda uma 2ª mensagem depois do painel (26/11).

Executa o botão com Discord e banco de mentira e confere o que vai pro canal:
- recrutamento: painel (com a menção e o botão Fechar) e, logo depois, a 2ª mensagem;
- 2ª mensagem "-" ou sem cadastro: só o painel;
- 2ª mensagem falha ao enviar: o painel já foi e quem abriu não recebe aviso de erro;
- suporte: só o painel.
Uso:  python test_ticket_recrutamento_2.py
"""
import asyncio
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import database
import tickets

msgs_banco = {}


async def run_db(fn, *args):
    n = fn.__name__
    if n == 'reservar_ticket':
        return 7
    if n == 'get_permission_roles':
        return []
    if n == 'confirmar_ticket':
        return True
    if n == 'get_ticket_message':
        return msgs_banco.get(args[0])
    return None

database.run_db = run_db


class Canal:
    id, mention = 555, '#ticket'
    def __init__(self, falha_na=None):
        self.enviadas, self.falha_na = [], falha_na
    async def send(self, *a, **kw):
        if self.falha_na == len(self.enviadas):
            raise RuntimeError('rate limit')
        self.enviadas.append(kw)


class Aviso:
    async def delete(self, **kw): pass


class Follow:
    def __init__(self): self.msgs = []
    async def send(self, t, **kw):
        self.msgs.append(t)
        return Aviso()


async def abrir(tipo, falha_na=None):
    canal = Canal(falha_na)

    async def criar(**kw):
        return canal

    guild = types.SimpleNamespace(default_role='todos', me='bot', roles=[], create_text_channel=criar,
                                  get_channel=lambda i: None)

    class Membro:
        id, display_name, name, mention = 9, 'Fulano', 'fulano', '@f'
        display_avatar = types.SimpleNamespace(url='')

    async def defer(**kw): pass
    i = types.SimpleNamespace(guild=guild, user=Membro(), channel=types.SimpleNamespace(category=None),
                              response=types.SimpleNamespace(defer=defer), followup=Follow())
    await tickets.TicketButton(tipo).callback(i)
    return canal, i.followup.msgs


def desc(kw):
    e = kw.get('embed')
    return e.description if e else None


async def rodar():
    painel = {'ticket_type': 'recrutamento', 'title': 'Recrutamento XnoMercy', 'message': 'PERGUNTAS'}
    segunda = {'ticket_type': 'recrutamento_2', 'title': 'Como funciona', 'message': 'SEGUNDA'}

    print('\n-- recrutamento com a 2ª mensagem cadastrada')
    msgs_banco.clear(); msgs_banco.update(recrutamento=painel, recrutamento_2=segunda)
    c, avisos = await abrir('recrutamento')
    checar(len(c.enviadas) == 2, f'manda 2 mensagens ({len(c.enviadas)})')
    checar(desc(c.enviadas[0]) == 'PERGUNTAS' and c.enviadas[0].get('view') is not None
           and c.enviadas[0].get('content') == '@f', 'a 1ª é o painel, com menção e Fechar')
    checar(len(c.enviadas) > 1 and desc(c.enviadas[1]) == 'SEGUNDA'
           and c.enviadas[1]['embed'].title == 'Como funciona', 'a 2ª é a mensagem nova, com título')
    checar(avisos and avisos[-1].startswith('✅'), f'confirma pra quem abriu ({avisos})')

    print('\n-- 2ª mensagem desligada com "-"')
    msgs_banco['recrutamento_2'] = {'title': 'x', 'message': '-'}
    c, _ = await abrir('recrutamento')
    checar(len(c.enviadas) == 1, f'só o painel ({len(c.enviadas)})')

    print('\n-- 2ª mensagem sem cadastro (banco antigo)')
    msgs_banco.pop('recrutamento_2')
    c, _ = await abrir('recrutamento')
    checar(len(c.enviadas) == 1, f'só o painel ({len(c.enviadas)})')

    print('\n-- título "-" vira mensagem sem título')
    msgs_banco['recrutamento_2'] = {'title': '-', 'message': 'SEGUNDA'}
    c, _ = await abrir('recrutamento')
    checar(len(c.enviadas) == 2 and c.enviadas[1]['embed'].title is None, 'sem título')

    print('\n-- 2ª mensagem falha ao enviar')
    msgs_banco['recrutamento_2'] = segunda
    c, avisos = await abrir('recrutamento', falha_na=1)
    checar(len(c.enviadas) == 1 and desc(c.enviadas[0]) == 'PERGUNTAS', 'o painel foi')
    checar(avisos and avisos[-1].startswith('✅'), f'quem abriu não vê erro ({avisos})')

    print('\n-- suporte não ganha 2ª mensagem')
    msgs_banco['suporte'] = {'title': 'Suporte', 'message': 'SUP'}
    c, _ = await abrir('suporte')
    checar(len(c.enviadas) == 1, f'só o painel ({len(c.enviadas)})')


asyncio.run(rodar())
print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('tudo ok')
