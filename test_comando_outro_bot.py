"""Comando de "!" de outro bot não vira erro no log do bot (OPS-06).

Revisão de dezembro. O bot só usa comandos de barra, mas o prefixo "!" continua
ligado: "!play" e outros comandos dos bots de música caíam no tratador padrão do
discord.py, que registra "Ignoring exception in command None" como erro. Desde que
erro sai como erro no Railway (QUA-01), isso suja o filtro de erros.

Roda o tratador de verdade: comando que não existe é ignorado em silêncio, e
qualquer outro erro de comando continua no log. Uso:  python test_comando_outro_bot.py
"""
import asyncio
import logging
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


from discord.ext import commands  # noqa: E402
import main  # noqa: E402

registros = []


class Coletor(logging.Handler):
    def emit(self, registro):
        registros.append(registro)


log = logging.getLogger('discord.ext.commands.bot')
log.addHandler(Coletor())
log.setLevel(logging.DEBUG)
log.propagate = False
ctx = types.SimpleNamespace(command=None, cog=None)


def erros_no_log(erro):
    registros.clear()
    asyncio.run(main.bot.on_command_error(ctx, erro))
    return [r for r in registros if r.levelno >= logging.ERROR]


checar(not erros_no_log(commands.CommandNotFound('Command "play" is not found')),
       '"!play" de outro bot: nada no log de erro')
checar(bool(erros_no_log(commands.CheckFailure('falhou a checagem'))),
       'outro erro de comando continua indo pro log')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: comando de "!" de outro bot não suja o log')
