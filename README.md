# Agente de cobrança com IA (Kommo + WhatsApp)

Agente que cobra clientes em atraso, negocia dentro da política e fecha acordos, conversando
pelo WhatsApp que já está conectado na Kommo (via widget "Agente IA" + Salesbot).

## Arquitetura

```
Cliente (WhatsApp)
   │
   ▼
Kommo ──webhook "Mensagem recebida"──► POST /kommo/mensagem
   ▲                                     │  filtra canal, etapa e tag "atendimento-humano"
   │                                     │  áudio → transcrição, imagem → descrição (Groq)
   │                                     │  agrupa mensagens seguidas (8 s)
   │◄──── POST /api/v2/salesbot/run ─────┘
   │
Salesbot → bloco "Agente IA" ──widget_request──► POST /kommo/agente
   ▲                                                │
   │                                                ▼
   │                                       Agente (LLM + ferramentas)
   │                                         ├─ verificar_identidade    ─► carteira importada
   │                                         ├─ consultar_dividas      ─► carteira importada
   │                                         ├─ simular_acordo         ─► regras (limites no código)
   │                                         ├─ fechar_acordo          ─► sistema de cobrança
   │                                         └─ transferir_para_humano ─► tag + tarefa na Kommo
   │                                                │
   └──────── POST return_url (resposta) ◄───────────┘

Kommo ──webhook "Lead adicionado / Mudança de etapa"──► POST /kommo/etapa
         (define quais leads a IA atende: os que estão nas colunas ETAPAS_IA)
```

### Princípios
1. **A IA conversa; o código decide os números.** Descontos, parcelas e valores saem de
   `app/negociacao/regras.py`. A IA só apresenta propostas devolvidas pela ferramenta, e só fecha
   acordo com um `proposta_id` gerado por ela, então não há como fechar valor inventado.
2. **Identidade antes da dívida.** Nenhum dado é revelado antes de confirmar o CPF.
3. **Transbordo claro.** Contestação, pedido de humano, Procon/advogado, luto ou desemprego grave, ou erro
   geram a tag `atendimento-humano`, uma nota e uma tarefa, e a IA para de responder aquele lead.
   Quando o cliente conta que está doente, a Clara acolhe e segue o atendimento.
4. **O funil manda.** A IA atende só os leads nas colunas configuradas. A coluna muda pelo
   estado comprovado da conversa; a IA só registra sinais. Para tirar um lead da IA,
   mova-o de coluna ou coloque a tag.
5. **Tudo registrado.** Histórico por lead, propostas e acordos no banco, nota no lead quando fecha.

## Tecnologia

| Peça | Escolha | Por quê |
|---|---|---|
| Linguagem/API | Python 3.11+ e FastAPI | ecossistema de IA, assíncrono, simples de manter |
| IA | Groq (OpenAI-compatível, free tier), com ferramentas | padrão `openai/gpt-oss-120b`; chave em `GROQ_API_KEY` |
| Áudio e imagem | Whisper (`MODELO_TRANSCRICAO`) e modelo de visão (`MODELO_VISAO`) na Groq | o arquivo é lido em memória e descartado; links de anexo não vão para o log |
| Banco | SQLite para começar, **Postgres** em produção | histórico, propostas e acordos com auditoria |
| Fila/estado | em memória (1 processo) → **Redis** ao escalar | agrupamento de mensagens e controle de execução |
| Hospedagem | qualquer servidor com HTTPS (Docker, Railway, Render, VPS) | a Kommo precisa alcançar os endpoints |

## Estrutura

```
app/
  main.py              endpoints (webhooks e widget)
  orquestrador.py      filtro, agrupamento, disparo do Salesbot, transbordo, fallback
  config.py            configurações (.env)
  db.py                tabelas: leads atendidos, pendentes, conversas, propostas, acordos
  kommo/
    cliente.py         API da Kommo (lead, salesbot/run, return_url, tag, nota, tarefa)
    webhooks.py        leitura dos webhooks (form-urlencoded)
    auth.py            validação do JWT do widget
  agente/
    prompt.py          prompt anterior, mantido como referência
    prompt_v2.py       prompt anterior, mantido como referência
    prompt_v3.py       persona Clara, conversa sem roteiro e diretrizes
    conversa.py        diagnóstico antes da proposta e revisão da resposta
    midia.py           áudio vira transcrição e imagem vira descrição
    ferramentas.py     ferramentas e execução
    agente.py          laço modelo ↔ ferramentas com histórico
  negociacao/
    regras.py          política de descontos e parcelas por faixa de atraso
  dividas/
    repositorio.py     identidade e dívidas da carteira importada; acordo ainda em stub
    carteira.py        leitura da planilha e vínculo do lead pelo telefone
  funil/               estado comprovado e movimentação das colunas
  static/
    importar.html      tela para enviar a planilha da carteira
tests/test_fluxo.py    testes sem rede
```

## Como rodar

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # preencha tokens, chave da IA e ETAPAS_IA
pytest -q                   # testes locais
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## Configurar na Kommo
1. **Bloco Agente IA** (widget 1.0.4) no Salesbot: URL = `https://SEU_DOMINIO/kommo/agente`.
   Depois do bloco, envie `{{json.resposta}}` no chat quando `{{json.tem_resposta}}` for `1`.
   Use `{{json.acao}}` para o caminho de transbordo (`humano`) ou silêncio (`nada`).
   Remova os gatilhos do bot.
2. **Webhooks da conta** (Configurações → Integrações → Web hooks):
   - `https://SEU_DOMINIO/kommo/mensagem` → evento **Mensagem recebida**
   - `https://SEU_DOMINIO/kommo/etapa` → eventos **Lead adicionado** e **Mudança de etapa**
3. Preencha `ETAPAS_IA` com os `status_id` das colunas que a IA atende e faça uma carga inicial
   dos leads que já estão nelas.
   Para o agente mover o funil, preencha também `PIPELINE_ID`, `ETAPA_INTENCAO_REGULARIZAR`,
   `ETAPA_IDENTIFICACAO_INTERESSE`, `ETAPA_EM_CONTRATO` e `ETAPA_NEGOCIACAO_ACORDADA`.
   A assinatura do contrato entra por `POST /contrato/assinado` com o `DISPARO_TOKEN`.
   Inclua essas colunas em `ETAPAS_IA` enquanto a IA ainda deve responder.
4. No Coolify, `DISPARO_TOKEN` precisa estar preenchido, com Runtime em **Available in the container**.
   Depois de alterar a variável, faça um novo deploy. Se o token tiver `$`, marque a interpolação como literal.
   Importe a base de cobrança (`Cpf`, `NomeCliente`, `ContatoCliente`, `Credito`, `SaldoGeral`,
   `Atraso`, `VenctoMaisAtrasado`, `NomeProduto`):
   pela tela `https://SEU_DOMINIO/importar`, com o `DISPARO_TOKEN` e o arquivo `.xlsx` ou `.csv`.
   A API continua em `POST /carteira` com `Authorization: Bearer DISPARO_TOKEN` e o arquivo no campo `arquivo`.
   O lead da Kommo entra na carteira quando o telefone do contato bate com `ContatoCliente`.

## Antes de ir para produção (pendências)
- [ ] Ligar o registro do acordo, Pix e boleto ao sistema real. A carteira já sai da planilha importada.
- [ ] Validar as faixas de `regras.py` com a área de cobrança.
- [ ] Revisar `prompt.py` com o jurídico (CDC art. 42, LGPD, horários de cobrança).
- [ ] Confirmar nomes dos campos dos webhooks e o endpoint `salesbot/run` no primeiro teste real
      (ative log DEBUG para ver o corpo bruto).
- [ ] Postgres + Redis e mais de um processo.
- [ ] Painel de acompanhamento: conversas, acordos fechados, taxa de transbordo.
- [ ] Janela de 24h do WhatsApp: fora dela, retomar contato só com template aprovado.
