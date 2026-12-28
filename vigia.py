"""Vigia: o bot avisa o dono do servidor por DM quando o site ou o banco cai e quando volta.

Pedido de 15/10/2026: "aviso quando o site ou o bot cair". Antes ninguem sabia
que algo tinha caido ate um membro reclamar. A outra metade (o bot cair) fica no
site: o bot grava um sinal de vida no banco a cada minuto (vigia_bater) e o site
avisa se ele parar - um vigia o outro, porque quem caiu nao consegue avisar.

3 falhas seguidas (3 min) antes de avisar: um deploy do site ou uma oscilacao
de rede nao pode virar alarme falso.

O banco e' conferido pelo proprio sinal de vida: o /login do site abre sem ele, e em
22/12/2026 saldo, eventos e regear falharam por uma hora sem ninguem saber (V3-22).
"""
import asyncio
import os
import sys
import time

import requests
from discord.ext import commands, tasks

import config
import database

SITE_URL = os.getenv('SITE_URL', 'https://xnomercy.com').rstrip('/')
FALHAS_PARA_AVISAR = 3
BANCO_LENTO = 10     # segundos; o sinal de vida leva milésimos


def site_responde(url=SITE_URL):
    """None se respondeu; senao o motivo, pra ir na DM."""
    try:
        r = requests.get(url + '/login', timeout=15, allow_redirects=False)
        if r.status_code < 500:
            return None
        return f'HTTP {r.status_code}'
    except requests.RequestException as e:
        print(f'[vigia] erro ao abrir o site: {e!r}', flush=True, file=sys.stderr)
        return 'não respondeu a tempo' if isinstance(e, requests.Timeout) else 'não consegui conectar'


class Vigia(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.fora = {}             # o que está falhando -> {'falhas', 'desde', 'avisado'}
        self.minuto.start()

    def cog_unload(self):
        self.minuto.cancel()

    async def _dm_dono(self, texto):
        alvo_id = os.getenv('ALERTA_DISCORD_ID', '').strip()
        try:
            if alvo_id.isdigit():
                alvo = self.bot.get_user(int(alvo_id)) or await self.bot.fetch_user(int(alvo_id))
            else:
                guild = config.get_home_guild(self.bot)
                alvo = guild.owner or await self.bot.fetch_user(guild.owner_id)
            await alvo.send(texto)
            return True
        except Exception as e:
            print(f'[vigia] nao consegui mandar DM: {e!r}', flush=True, file=sys.stderr)
            return False

    async def _acompanhar(self, nome, motivo, caiu, voltou):
        """Conta as falhas seguidas de `nome` e manda uma DM na queda e outra na volta."""
        if motivo is None:
            antes = self.fora.pop(nome, None)
            if antes and antes['avisado']:
                await self._dm_dono(f'🟢 {voltou} Ficou fora uns {(time.time() - antes["desde"]) / 60:.0f} min.')
            return
        f = self.fora.setdefault(nome, {'falhas': 0, 'desde': time.time(), 'avisado': False})
        f['falhas'] += 1
        print(f'[vigia] {nome}: {motivo} - {f["falhas"]}x seguidas', flush=True)
        if f['falhas'] >= FALHAS_PARA_AVISAR and not f['avisado']:
            f['avisado'] = await self._dm_dono('🔴 ' + caiu.format(motivo=motivo))

    async def conferir_site(self):
        motivo = await asyncio.get_running_loop().run_in_executor(None, site_responde)
        await self._acompanhar(
            'site', motivo,
            f'**O site caiu** ({SITE_URL}): {FALHAS_PARA_AVISAR} tentativas seguidas sem resposta '
            '({motivo}).\n> Confira o serviço do site no Railway. Eu aviso aqui quando ele voltar.',
            f'**O site voltou** ({SITE_URL}).')

    async def conferir_banco(self):
        """Dá o sinal de vida do bot, que é também a prova de que o banco responde."""
        inicio = time.monotonic()
        try:
            bateu = await database.run_db(database.vigia_bater, 'bot')
        except Exception as e:
            print(f'[vigia] sinal de vida: {e!r}', flush=True, file=sys.stderr)
            bateu = False
        demora = time.monotonic() - inicio
        motivo = ('não respondeu' if not bateu else
                  f'levou {demora:.0f} s para responder' if demora > BANCO_LENTO else None)
        await self._acompanhar(
            'banco', motivo,
            f'**O banco de dados está com problema**: {FALHAS_PARA_AVISAR} tentativas seguidas ({{motivo}}). '
            'Saldo, eventos, regear e builds não funcionam sem ele.\n'
            '> Confira o Postgres no Railway. Eu aviso aqui quando ele voltar.',
            '**O banco de dados voltou**.')

    @tasks.loop(minutes=1)
    async def minuto(self):
        await self.conferir_banco()
        await self.conferir_site()

    @minuto.before_loop
    async def antes(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Vigia(bot))
