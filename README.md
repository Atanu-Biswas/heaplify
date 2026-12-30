<div align="center">

# Heaplify Stock Research

**A personal AI research agent for Indian (NSE) stocks.**

Search a company, upload its Screener file, and watch seven AI agents study it: financial
statements, stock exchange filings, news and web research. When they finish, you get a checked
report as PDF and HTML.

[![License: MIT](https://img.shields.io/badge/License-MIT-teal.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-compose-2496ED?logo=docker&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-agents-1C3C3C)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)

[Quick start](#quick-start) · [How it works](#how-it-works) · [Use it](#use-it) ·
[Configuration](#configuration) · [API](#api) · [Demo](#demo) ·
[Data sources](#data-sources-and-terms-of-use)

<img src="docs/images/app.png" alt="The app: a company is chosen, its Screener file is uploaded and the analysis can start" width="860">

</div>

## Features

- **Any NSE share.** Search by name or symbol. Only listed shares are offered, so Reliance
  Industries and Reliance Power cannot be mixed up.
- **Live view.** See every agent, every step and every AI call while it happens, with its model,
  time and tokens.
- **Checked report.** Numbers and dates must exist in the sources, and a second AI call checks
  every statement. Wrong statements are corrected or left out.
- **Score from code.** The AI grades fixed criteria; the score is calculated in code from the
  median of three gradings.
- **Runs on your computer**, with your own API keys. Nothing is sent anywhere except to the data
  sources, the AI models and, if you set it up, Langfuse.
- **Traceable.** With [Langfuse](https://langfuse.com), every run has a trace with the tokens and
  cost of each AI call.

## Quick start

You need [Docker](https://docs.docker.com/get-docker/) and the keys listed under
[Requirements](#requirements).

```bash
git clone https://github.com/Atanu-Biswas/heaplify.git
cd heaplify
cp .env.example .env          # then add your keys to .env
docker compose up -d
```

Open **http://127.0.0.1:8000**. The first start builds the app, which takes a few minutes.

Docker starts the app and its PostgreSQL database together, and the app creates its tables by
itself. Your analyses, reports and uploaded files are kept between starts. Stop it with
`docker compose down`; `docker compose down -v` also deletes the stored data.

### Requirements

| What | Why |
|---|---|
| [OpenRouter](https://openrouter.ai) API key | All AI calls and the web search. One analysis costs roughly $0.25 to $0.40 with the models of `.env.example` |
| [Upstox](https://upstox.com/developer/) access token | Prices and financial statements |
| Free [Screener](https://www.screener.in) account | The ten-year financial history of a company, which you export yourself |
| [Langfuse](https://langfuse.com) project (optional) | Traces of every run |

## How it works

```mermaid
flowchart LR
    A[Stock symbol] --> B[Financial performance]
    A --> C[Financial health]
    A --> D[Valuation]
    A --> E[Management & governance]
    A --> F[News & events]
    B & C & D & E & F --> G[Growth potential]
    G --> H[Final score and summary]
    H --> I[PDF and HTML report]
```

The first five agents work at the same time. The growth agent waits for all of them and searches
the web only for what they did not find. The final agent then scores the company and writes the
summary.

| Agent | What it does | Data |
|---|---|---|
| Financial performance | Revenue, margins, profit and returns on capital | Upstox, Screener file |
| Financial health | Debt, liquidity and cash flow | Upstox, Screener file |
| Valuation | Price multiples, today and in the past | Upstox, Screener file |
| Management & governance | Board, ownership, related parties, sustainability | NSE filings |
| News & events | Important news of the past year | Yahoo Finance |
| Growth potential | Growth drivers, risks and analyst views, in at most three rounds of web research | Web search, results of the other agents |
| Final agent | Scores the company and writes the summary | Results of all agents |

<p align="center">
  <img src="docs/images/agents.png" alt="Timeline of one run: five agents in parallel, then the growth agent and the final agent" width="820">
  <br><sub>One run of the <a href="#demo">demo</a>, with a fictional company</sub>
</p>

### Keeping the results reliable

- **The code calculates, not the AI.** Agents grade fixed criteria or copy figures from their
  sources. Ratios, growth rates and the score are calculated in code.
- **Several gradings.** The final agent grades each stock three times, and the median counts.
- **Checked text.** Numbers and dates in the summary must exist in the sources, and a second AI
  call checks the meaning. Wrong statements are rewritten and checked again.
- **Missing data is not guessed.** It counts as neutral. A stock with too little data gets no rank.
- **Never another company's data.** Files and filings are matched by ISIN or exact symbol, never
  by a similar name. An uploaded file must belong to the chosen company.

### Score

| Part | Weight |
|---|---|
| Financial quality | 25% |
| Business quality | 20% |
| Growth potential | 15% |
| Valuation attractiveness | 25% |
| Management & governance | 15% |

## Use it

1. **Find the company.** Type its name or NSE symbol, such as `infosys` or `TCS`, and choose it
   from the list.
2. **Upload its Screener file.** The app links to the company's page on Screener. Log in there,
   click **Export to Excel** and upload the downloaded file in the app. The app checks that the
   file is readable, contains figures and belongs to the chosen company, and keeps it in the
   database. Next time it is used again, until you upload a newer one.
3. **Start the analysis** and follow it. Click an agent to see only its steps and, once it has
   finished, its output.
4. **Read the report** in the app, or download it as a PDF. Past analyses stay available under
   *Past analyses*.

One analysis takes about 7 minutes, longer for a company's first one, because its NSE filings are
summarised once and then stored.

> [!NOTE]
> Screener allows personal, non-commercial use. This app never logs in to Screener and never
> downloads from it: you export each file yourself with your own account and upload it. Please
> follow the terms of use of all data sources.

## Configuration

All settings are in `.env`; `.env.example` lists them with working defaults.

| Setting | Meaning |
|---|---|
| `OPEN_ROUTER_API_KEY` | Key for all AI calls and the web search |
| `OPEN_ROUTER_..._MODEL` | AI model of each agent |
| `UPSTOX_ACCESS_TOKEN` | Access to Upstox data |
| `MANAGMENT_AND_GOVERNANCE_REFRESH` | `TRUE` fetches new NSE filings, `FALSE` uses only stored ones. Use `TRUE` for the first analysis of a stock |
| `MAX_CONCURRENT_ANALYSES` | Analyses that run at the same time; more are queued |
| `LANGFUSE_...` | Tracing; off while the keys are empty |
| `DATABASE_URL` | PostgreSQL connection. Docker sets it for you |

### Run it without Docker

You need Python 3.10 or newer, PostgreSQL and the system libraries of
[WeasyPrint](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html) (Pango) for the PDF.
`docker compose up -d db` starts only the database, with the settings of `.env.example`.

```bash
python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -e .
python -m stock_research.api  # or: stock-research
```

## API

The app uses an HTTP API, which you can also call yourself. Its interactive documentation is at
`/docs` of the running server.

| Request | Result |
|---|---|
| `GET /stocks?q=infosys` | NSE shares whose name or symbol matches |
| `GET /stocks/{symbol}` | One share, its Screener page and its uploaded file, if any |
| `PUT /stocks/{symbol}/workbook` | Uploads a Screener export; the request body is the Excel file |
| `POST /analyses` | Starts one analysis per stock in parallel and returns the run ids at once |
| `GET /runs` | Runs and their status; filter with `symbol` or `batch_id` |
| `GET /runs/{run_id}` | Status, score and the summary of every finished agent |
| `GET /runs/{run_id}/events?after=0` | What the agents did, step by step |
| `GET /runs/{run_id}/agents/{agent}` | Complete output of one agent |
| `GET /runs/{run_id}/report?format=pdf` | Report as `pdf` or `html` |
| `GET /ranking` | Stocks by their newest score |

Body of `POST /analyses`:

```json
{"symbols": ["RELIANCE", "TCS", "INFY"]}
```

A run is `queued`, `running`, `completed`, `partial` (finished, but something is missing, see
`errors`) or `failed`.

To analyse one stock from the command line and print the result as JSON:

```bash
python -m stock_research.main --symbol TCS --screener-file ~/Downloads/TCS.xlsx
```

`--screener-file` is needed only the first time, or to replace the stored file.

> [!WARNING]
> The app has no login and listens only on your own computer (`127.0.0.1`). Do not make it
> reachable for others without adding protection. Run one server process only.

## Database

| Table | Content |
|---|---|
| `screener_workbooks` | The uploaded Screener file of each stock |
| `stock_symbols` | Every analysed stock |
| `analysis_runs` | Every analysis: status, times, report files, link to its trace |
| `agent_results` | Complete output and summary of every agent in every analysis |
| `run_events` | Every step of every analysis, for the live view |
| `stock_scores` | Scores used for the ranking. Only scores with the same `method` are comparable |
| `data_sources`, `source_runs`, `source_records` | NSE filings with their versions, so that unchanged filings are not processed again |

## Project structure

```
stock_research/
├── api.py                 The app and its HTTP API
├── web/                   The page of the app
├── progress.py            Live steps of the agents
├── analysis_service.py    Runs several analyses in parallel and stores the results
├── graph.py               Order of the agents
├── agents/                One folder per agent, with its instructions as Markdown files
├── data_collection/       NSE filings, Upstox, the NSE share list and checks of Screener files
├── database/              Tables and access to them
├── report/                PDF and HTML report
├── observability.py       Tracing with Langfuse
└── unit_test/             Tests
demo/                      A replay of one run, with a fictional company
```

To add an agent that works independently, write a function that takes the state and returns its
result, and register it in `AGENT_NODES` in `graph.py`.

## Tests

```bash
python -m unittest discover -s stock_research/unit_test -t .
```

Most tests use a fictional company and fake AI answers, and need no keys. Database tests use a temporary schema and are
skipped if no database is available. Tests with real data run only when the keys are set and the
stock's Screener file is uploaded.

## Demo

Open `demo/index.html` in a browser. It replays one run step by step and contains a sample report.
The company in it is fictional, and the AI answers are example data. To build the page again, run
`python demo/build.py`. This needs no keys, but `pdftoppm` (Poppler) must be installed.

## Data sources and terms of use

This repository contains code only. It ships no data from NSE, Screener, Upstox or Yahoo Finance:
the example data in the tests and the demo is made up.

| Source | How the app uses it |
|---|---|
| NSE | Reads public corporate filings (governance, shareholding, related parties, sustainability) from the NSE website, only when you start an analysis and `MANAGMENT_AND_GOVERNANCE_REFRESH=TRUE`. Filings are stored in your own database, so unchanged ones are not fetched again |
| Screener | Never accessed by the app. You export the file yourself with your own account and upload it |
| Upstox | Its official API, with your own access token |
| Yahoo Finance | Public news pages of the company, when you start an analysis |
| Web search | Through OpenRouter, with your own key |

You run the app on your own computer, and every request is made by you. **You are responsible for
following the terms of use of each source**, which can restrict automated access, the amount of
requests and the use of their data. Use the app for your own, non-commercial research, keep the
number of requests low (set `MANAGMENT_AND_GOVERNANCE_REFRESH=FALSE` when the stored filings are
recent enough), and do not publish or sell the data you collect. Stop using a source if its owner
asks you to.

The author is not affiliated with NSE, Screener, Upstox or Yahoo, and their names are used only to
say where data comes from.

## Disclaimer

This project is for research and education. The results are made by AI from public data and can be
wrong or incomplete. They are not investment advice, and no one should buy or sell securities
because of them. This is not legal advice either: if you are unsure whether a use is allowed, read
the terms of the source or ask a lawyer.

## License

[MIT](LICENSE) © 2026 Atanu Biswas
