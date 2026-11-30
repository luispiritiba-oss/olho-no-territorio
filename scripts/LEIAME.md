# Atualização automática e alertas (app 1.10.0)

## O que roda sozinho
`.github/workflows/atualizar-dados.yml` roda todo dia 1º do mês (06h17 de Brasília):

1. `scripts/atualizar.py` baixa de novo:
   - **Mineração** (ANM/SIGMINE, filtro espacial da Bahia) → `d/t/*.json` e listas de fase/substância/uso em `d/base.json`;
   - **CEFIR coletivos** (SICAR, PCT e AST; nomes, segmento e famílias do INEMA/GeoBahia) → `carc` em `d/base.json`;
   - **Energia (EPE)**: só verifica se as camadas mudaram; se mudaram, avisa (a recarga dessa base ainda é manual);
   - **MapBiomas** (de setembro a dezembro): verifica se já saiu o ano seguinte; se saiu, avisa para refazer a coleta.
   Cada fonte é independente. Se uma falhar ou se o número de itens variar mais de 15%, nada dela é gravado e a data anterior continua valendo.
2. `scripts/monitor.py` recalcula a situação dos territórios e compara com o **marco zero** (`d/monitor/marco-zero.json`, gravado em 30/11/2026 e nunca alterado) e com o mês anterior. Grava `d/monitor/situacao.json` e o histórico `d/monitor/alertas.json`.
3. Grava no repositório (o GitHub Pages publica sozinho) e, se houver alerta, falha ou aviso, abre uma *issue* no GitHub (quem acompanha o repositório recebe por e-mail).

`d/fontes.json` guarda a data de leitura de cada base. O app mostra essas datas no topo de cada relatório (tela e PDF) e, quando a versão muda, troca a cópia guardada no celular.

## Rodar à mão
No GitHub: aba **Actions** › *Atualizar bases e alertas dos territórios* › **Run workflow** (modo `mensal`, `anual` ou `tudo`).

No computador (Python 3 + numpy), na pasta do repositório:
```
python scripts/atualizar.py mensal
python scripts/monitor.py
```
Útil se algum servidor do governo recusar conexões vindas do GitHub (que roda fora do Brasil).

## Refazer o marco zero
Apague `d/monitor/marco-zero.json` e rode `python scripts/monitor.py`. Só faça isso se a equipe decidir recomeçar a contagem.
