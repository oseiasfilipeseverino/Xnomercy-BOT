"""Quem sai do servidor: o aviso no canal de saídas, sem a DM que nunca chegava (V3-07).

Em 7 dias saíram 27 pessoas e as 27 DMs falharam: quem saiu não divide mais servidor com o
bot, e o Discord recusa. A despedida é o aviso no canal; o teste dela aparece para quem pediu.
Uso:  python test_despedida.py
"""
import asyncio
import contextlib
import io
import os
import pathlib
import sys
import types

os.environ['DATABASE_URL'] = 'postgresql://x:x@127.0.0.1:1/x'
sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import database
import help_cmd
import welcome as W

config = {}


async def run_db(fn, *a, **kw):
    if fn.__name__ == 'set_config':
        config[a[0]] = a[1]
        return None
    return config.get(a[0], '')

database.run_db, W.is_financial = run_db, lambda m: True


class Destino:
    """Canal, DM ou resposta de comando: guarda o que recebeu."""
    def __init__(self, erro=None):
        self.recebeu, self.erro = [], erro

    async def send(self, texto=None, embed=None, ephemeral=None, **kw):
        if self.erro:
            raise self.erro
        self.recebeu.append((texto, embed, ephemeral))


canal, dm = Destino(), Destino()
guild = types.SimpleNamespace(get_channel=lambda i: canal if i == 9 else None)
pessoa = types.SimpleNamespace(id=1, mention='<@1>', display_name='Fulano', guild=guild, bot=False, send=dm.send,
                               display_avatar=types.SimpleNamespace(url='https://exemplo.test/a.png'))
cog = W.WelcomeCog.__new__(W.WelcomeCog)


def sair():
    log = io.StringIO()
    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        asyncio.run(W.WelcomeCog.on_member_remove(cog, pessoa))
    return log.getvalue()


print('\n-- alguém sai do servidor')
config.update(channel_saidas_membros='9', goodbye_title='Tchau', goodbye_message='{nome} saiu.')
log = sair()
checar([(e.title, e.description) for _, e, _ in canal.recebeu] == [('Tchau', 'Fulano saiu.')],
       f'o aviso sai no canal de saídas ({len(canal.recebeu)})')
checar(dm.recebeu == [] and 'DM' not in log, f'e nenhuma DM é tentada ({log.strip()!r})')
canal.recebeu.clear()
config['channel_saidas_membros'] = ''
checar('Erro' not in sair() and canal.recebeu == [], 'sem canal configurado: não quebra')
config['channel_saidas_membros'], canal.erro = '9', RuntimeError('sem acesso')
checar('sem acesso' in sair(), 'canal que recusa: o log diz por quê')
canal.erro = None

print('\n-- os comandos')


def comando(nome, *a):
    resposta = Destino()

    async def adiar(**kw): pass
    inter = types.SimpleNamespace(user=pessoa, guild=guild, response=types.SimpleNamespace(defer=adiar), followup=resposta)
    asyncio.run(getattr(W.WelcomeCog, nome).callback(cog, inter, *a))
    return resposta.recebeu


r = comando('testar_despedida', None)
checar(len(r) == 1 and r[0][1] is not None and r[0][1].description == 'Fulano saiu.' and r[0][2] is True and dm.recebeu == [],
       f'/testar_despedida mostra o aviso só para quem pediu, sem mandar DM ({len(r)})')
r = comando('configurar_despedida', 'Até', '{nome} foi')
rodape = r[0][1].footer.text if r and r[0][1] else ''
checar('canal de saídas' in rodape and 'DM' not in rodape and config['goodbye_message'] == '{nome} foi',
       f'/configurar_despedida diz onde o aviso sai ({rodape!r})')
for c in (W.WelcomeCog.configurar_despedida, W.WelcomeCog.testar_despedida):
    checar('DM' not in c.description, f'/{c.name}: a descrição não promete DM ({c.description!r})')
ajuda = {nome: texto for _, _, cmds in help_cmd.COMMAND_GROUPS for nome, texto in cmds if 'despedida' in nome}
checar(len(ajuda) == 2 and not any('DM' in t for t in ajuda.values()), f'nem o /ajuda ({ajuda})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: a despedida sai no canal, e só')