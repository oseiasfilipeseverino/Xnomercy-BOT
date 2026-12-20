"""Cores dos embeds, as do kit de identidade visual (Identidade Visual XnoMercy/cores/tokens.css).

Antes eram 10 cores soltas pelos arquivos (gold, dark_gold, yellow, blurple,
purple, orange, dois hex...): cada mensagem do bot parecia de um app diferente.
Agora cada cor tem um significado e só existem estas três. O âmbar dos avisos
saiu em dezembro de 2026 (ID-1): não está no kit, e os avisos usam o ouro.
"""
import discord

OURO = discord.Color(0xC8963E)      # --xm-ouro: marca, informação, saldo, listas, avisos
VERMELHO = discord.Color(0xD7261E)  # --xm-cobra: evento, chamada, erro
VERDE = discord.Color(0x49AA19)     # --xm-sucesso: deu certo (pago, aprovado, registrado)

TODAS = (OURO, VERMELHO, VERDE)
