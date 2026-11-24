"""/transferir_saldo não mostra o saldo de ninguém pro canal (24/11/2026).

O comando fazia defer() PÚBLICO e depois mandava o erro com ephemeral=True. No
Discord, o 1º followup herda o defer: o ephemeral era ignorado e "❌ Saldo
insuficiente. Você tem X" aparecia pro canal inteiro. O anúncio de sucesso
também levava "Seu saldo agora" de quem transferiu.

Executa a callback com um Discord de mentira (sem banco). Uso:
python test_transferir_privado.py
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


import bank


class Resp:
    def __init__(self):
        self.defer_kw = None

    async def send_message(self, *a, **kw):
        raise AssertionError('não devia responder antes do defer neste caso')

    async def defer(self, **kw):
        self.defer_kw = kw


class Followup:
    def __init__(self, resp):
        self.resp, self.msgs = resp, []

    async def send(self, content=None, *, embed=None, ephemeral=False, **kw):
        # Igual ao Discord: o 1º followup depois do defer herda a visibilidade dele.
        if not self.msgs:
            privado = bool((self.resp.defer_kw or {}).get('ephemeral'))
        else:
            privado = ephemeral
        texto = (content or '') + ' ' + ' '.join(
            f'{f.name} {f.value}' for f in (embed.fields if embed else []))
        self.msgs.append((privado, texto))


def membro(i, nome):
    return types.SimpleNamespace(id=i, bot=False, display_name=nome, mention=f'<@{i}>',
                                 display_avatar=types.SimpleNamespace(url='http://x'),
                                 send=lambda *a, **kw: asyncio.sleep(0))


def rodar(transfer_ok):
    resp = Resp()
    inter = types.SimpleNamespace(user=membro(1, 'Remetente'), guild=None, response=resp)
    inter.followup = Followup(resp)

    async def run_db(fn, *a, **kw):
        if fn is bank.database.transfer_balance:
            return (True, 4_000_000) if transfer_ok else (False, None)
        if fn is bank.fmt_saldo:
            return '1.234.567'
        return None

    async def ler_valor(interaction, texto):
        return 1_000_000

    async def log(*a, **kw):
        return None

    bank.is_member = lambda u: True
    bank.database.run_db = run_db
    bank._ler_valor = ler_valor
    bank._log = log
    cog = bank.BankCog.__new__(bank.BankCog) if hasattr(bank, 'BankCog') else None
    cls = cog.__class__ if cog else next(v for v in vars(bank).values()
                                         if isinstance(v, type) and hasattr(v, 'transferir_saldo'))
    if cog is None:
        cog = cls.__new__(cls)
    asyncio.run(cls.transferir_saldo.callback(cog, inter, membro(2, 'Destino'), '1m', ''))
    return inter.followup.msgs


print('\n-- saldo insuficiente')
msgs = rodar(False)
checar(len(msgs) == 1 and 'Saldo insuficiente' in msgs[0][1], f'avisa o saldo insuficiente ({msgs})')
checar(all(privado for privado, _ in msgs), 'a mensagem com o saldo é só de quem usou o comando')

print('\n-- transferência feita')
msgs = rodar(True)
publicas = [t for privado, t in msgs if not privado]
privadas = [t for privado, t in msgs if privado]
checar(len(publicas) == 1 and '<@2>' in publicas[0], f'o canal vê a transferência ({publicas})')
checar(not any('4.000.000' in t or '4,000,000' in t or 'saldo' in t.lower() for t in publicas),
       'o anúncio público não mostra o saldo de quem transferiu')
checar(any('saldo agora' in t.lower() for t in privadas), 'quem transferiu vê o próprio saldo, em privado')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: /transferir_saldo não expõe saldo')
