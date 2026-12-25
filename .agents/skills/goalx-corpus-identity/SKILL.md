---
name: goalx-corpus-identity
description: Use for GoalX five-domain storage layout, three STRICT SQLite databases, RPO=0 protection, Bronze/Raw corpus self-heal, Source T tenure identity matching, and daily GFS backups.
---

# GoalX Five-Domain Storage & Corpus Identity

GoalX isolates persisted state by RPO class and keeps historical raw observations immutable so derived data can always be rebuilt without losing human judgments or ledger facts.

## Authoritative references

- Domain package ownership: [ADR-0008](../../../docs/adr/0008-domain-packages-own-their-tables.md)
- Source T trajectory corpus: [ADR-0010](../../../docs/adr/0010-srct-trajectory-corpus.md)
- CorpusStore data v2: [ADR-0011](../../../docs/adr/0011-corpusstore-data-v2.md)
- Cross-source entity mapping & identity: [ADR-0012](../../../docs/adr/0012-cross-source-entity-mapping.md) · [ADR-0013](../../../docs/adr/0013-team-name-identity-supply.md) · [ADR-0014](../../../docs/adr/0014-srct-tenure-identity-primary.md)

## Five-domain storage layout

| Domain | Path | RPO / Sync | Owned state |
| --- | --- | --- | --- |
| `workstation` | `workstation/workstation.sqlite` | **RPO=0**, `synchronous=FULL` | Bets, parlay legs, price timelines, settlements & reversals, live bankroll, cost ledger, strategy versions, review/blind evaluations |
| `reference` | `reference/reference.sqlite` | **RPO=0**, `synchronous=FULL` | Competitions, teams, venues, manual aliases, confirmed `SourceMatchLink` (with `contract_semantics`), **`jc_identity_adjudications`**, official `draw_results` & correction chains |
| `catalog` | `catalog/catalog.sqlite` | Rebuildable, `synchronous=NORMAL` | Dataset watermarks, `BuildPublication`, ingest logs, corrupt-part quarantine ledger, `raw_artifacts`, identity daily ledger, snapshot caches, backtest index |
| `lake` | `lake/` | Immutable Bronze + Parquet + raw | Tear-free batched Bronze shards, Zstd Parquet views, raw artifacts |
| `runtime` | `runtime/` | Transient | Advisory locks and alert cooldown state |

## Critical invariants

1. **RPO=0 protection**: never drop or overwrite `workstation.sqlite` or `reference.sqlite` without verified Online Backup API snapshots (`goalx_backend.storage_backup`, daily `core-backup` GFS 7d + 4w, SHA-256 verified before restore swap).
2. **Domain SQL ownership**: keep raw SQL inside its owning domain package (`data/`, `modelling/`, `evaluation/`, `betting/`), validated by `tach check`.
3. **Never compute inside an open SQLite write transaction**: Python's default legacy transaction control holds the write lock from the first DML statement until `commit()`. Finish network/inference work before opening writes, and keep `busy_timeout = 15000` + `ReadOnlyDbDep` for GET reads.
4. **Zero-network self-heal on corrupt Bronze/Raw parts**: quarantine corrupted shards in `catalog`, never delete immutable raw originals, and avoid re-hitting upstream during recovery.
5. **Identity matching**: treat Source T tenure identity as primary (`ADR-0014`), preserve `contract_semantics` on `source_match_links`, and keep all human `jc_identity_adjudications` inside `reference.sqlite` (RPO=0).
6. **Lock-free Parquet reads**: API endpoints read published atomic Parquet / memory views — never open persistent `corpus.duckdb` write locks per request.

## Verification

- Never touch live `~/goalx-data` or `data/goalx.db` in tests or development; isolate paths via `tmp_path`.
- Run `task arch-check`, `task lint`, `task type`, and relevant storage/identity pytest suites.
