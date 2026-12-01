"""Cérebro do mercado (F5, docs/mercado/plano.md seção 7): o Claude pela API, só por gatilho.

O Claude nunca clica, nunca vê credencial e nunca posta ordem. Ele devolve um JSON com esquema
(`advice.Advice`), e o código decide:
- **botões do motor** com validade e faixa (`advice.to_rows`), no modo conselho só depois do ok do
  dono no painel;
- **janela desconhecida** (dono, 01/12: "Escolhe, código filtra"): o Claude escolhe um botão, o
  código só aceita botão de fechar das ações do modal (`app/market/modals.rule_for`) e a regra
  fica salva; da 2ª vez fecha sem chamar o Claude;
- **teto de custo** pelo uso medido: US$ 2,30 por dia e US$ 70 por mês (`runner.BrainRunner`).
"""
