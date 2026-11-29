"""Rotina de mercado do Leveling Idle (câmbio cristal↔ouro, pedras e chaves), só para as contas de
MARKET_EMAILS / MARKET_GAME_USERS. Plano e decisões do dono em docs/mercado/plano.md.

Lê o estado pelo protocolo do jogo (quadros do WebSocket que o cliente já recebe) e age pela
interface (cliques sintéticos no DOM, `isTrusted=false`): nunca monta mensagem de protocolo à mão,
nunca simula presença, nunca responde anti-AFK.
"""
