# Tango data model

How the Tango objects downloaded by `tango-ingest` are laid out, how they link to each other, and which ones
depend on others at load time. Field names come from the `tango-python` 1.21.0 schemas (the same schemas the
shape files are generated from) and, for the endpoints the SDK does not model yet, from the
[MakeGov data dictionary](https://docs.makegov.com/data-dictionary/).

- [How a downloaded record is stored](#how-a-downloaded-record-is-stored)
- [Entity-relationship diagrams](#entity-relationship-diagrams)
- [Relationships](#relationships)
- [Load dependencies](#load-dependencies)
- [Simple layout per dataset](#simple-layout-per-dataset)
- [Field reference](#field-reference)

## How a downloaded record is stored

Every row is one line of gzipped JSON Lines. The API's object is kept untouched under `record`; `_meta` says
where and when it came from.

```json
{
  "_meta": {
    "run_id": "20261208T001500Z-a1b2c3",
    "dataset": "contracts",
    "partition": "fy2026",
    "page": 412,
    "url": "https://tango.makegov.com/api/contracts/",
    "params": {"fiscal_year": 2026, "limit": 100, "cursor": "..."},
    "shape_version": "3f9c0d2a71be",
    "fetched_at": "2026-12-08T00:42:10.123456Z",
    "sdk_version": "1.21.0",
    "parent_key": null
  },
  "record": {
    "key": "CONT_AWD_...",
    "piid": "...",
    "award_date": "2026-03-14",
    "recipient": {"uei": "...", "display_name": "..."},
    "parent_award": {"key": "CONT_IDV_...", "piid": "..."},
    "awarding_office": {"organization_id": "...", "office_code": "...", "agency_code": "..."},
    "transactions": [{"modification_number": "0", "obligated": 125000.0, "transaction_date": "2026-03-14"}]
  }
}
```

Files sit under `<output root>/raw/<dataset>/mode=<mode>/ingest_date=<date>/run_id=<id>/partition=<p>/`, and
each run's manifest under `<output root>/_manifests/<dataset>/`. Readers take only runs whose manifest status
is `complete` (or `needs_review`), and deduplicate on the dataset's key, keeping the newest `fetched_at`.

Nested objects come in three kinds:

| Kind | Examples | How to treat it |
| --- | --- | --- |
| Link to another dataset | `recipient.uei`, `parent_award.key`, `awarding_office.organization_id`, `opportunity_id` | Join to the other dataset's key |
| Code with a description | `naics`, `psc`, `set_aside`, `award_type`, `extent_competed` (`{code, description}`) | Keep as is, or join `code` to a reference dataset |
| Embedded child rows | `transactions`, `obligations_by_fiscal_year`, `dockets`, `attachments` | Explode into a child table keyed by the parent key |

## Entity-relationship diagrams

Only keys and link fields are shown; every field is in the [field reference](#field-reference). A field written
`a_b` in a diagram stands for the nested path `a.b` named in its comment.

### Awards, entities and vehicles

```mermaid
erDiagram
    ENTITY {
        string uei PK
        string cage_code
        string legal_business_name
        string primary_naics FK
    }
    CONTRACT {
        string key PK
        string piid
        date award_date
        int fiscal_year
        string recipient_uei FK "recipient.uei"
        string parent_award_key FK "parent_award.key"
        string vehicle_uuid FK "vehicle.uuid"
        string awarding_org_id FK "awarding_office.organization_id"
        string funding_org_id FK "funding_office.organization_id"
        string naics_code FK
        string psc_code FK
    }
    IDV {
        string key PK
        string piid
        string recipient_uei FK "recipient.uei"
        string parent_award_key FK "parent_award.key"
        string vehicle_uuid FK
        string gsa_contract_number FK "gsa_elibrary.contract_number"
        string awarding_org_id FK "awarding_office.organization_id"
    }
    VEHICLE {
        string uuid PK
        string solicitation_identifier
        string opportunity_id FK
        string organization_id FK
    }
    VEHICLE_AWARDEE {
        string vehicle_uuid FK "_meta.parent_key"
        string key FK "IDV key"
    }
    SUBAWARD {
        string key PK
        string award_key FK "prime contract key"
        string prime_awardee_uei FK
        string recipient_uei FK "subawardee"
    }
    OTIDV {
        string key PK
        string recipient_uei FK "recipient.uei"
    }
    OTA {
        string key PK
        string parent_award_key FK "parent_award.key"
        string recipient_uei FK "recipient.uei"
    }
    GSA_ELIBRARY_CONTRACT {
        string uuid PK
        string contract_number
        string uei FK
        string idv_key FK "idv.key"
        string sins FK "list of MAS SINs"
    }
    EXCLUSION {
        string exclusion_key PK
        string uei FK
        string organization_id FK
    }
    AWARD_ANNOUNCEMENT {
        string uuid PK
        string piids FK "list of PIIDs"
        string award_uuids FK "list of award keys"
        string awardee_uei FK "awardees[].uei"
    }

    ENTITY ||--o{ CONTRACT : "receives"
    ENTITY ||--o{ IDV : "holds"
    ENTITY ||--o{ OTA : "receives"
    ENTITY ||--o{ OTIDV : "holds"
    ENTITY ||--o{ SUBAWARD : "prime or sub recipient"
    ENTITY ||--o{ EXCLUSION : "is excluded by"
    ENTITY ||--o{ GSA_ELIBRARY_CONTRACT : "holds schedule"
    IDV ||--o{ CONTRACT : "task and delivery orders"
    IDV ||--o{ IDV : "child IDVs"
    OTIDV ||--o{ OTA : "orders"
    CONTRACT ||--o{ SUBAWARD : "subcontracts"
    VEHICLE ||--o{ IDV : "groups"
    VEHICLE ||--o{ VEHICLE_AWARDEE : "fan-out"
    GSA_ELIBRARY_CONTRACT |o--o| IDV : "same contract"
    CONTRACT ||--o{ AWARD_ANNOUNCEMENT : "announced in"
```

### Opportunities and financial assistance

```mermaid
erDiagram
    OPPORTUNITY {
        string opportunity_id PK
        string solicitation_number
        string latest_notice_id FK
        string awardee_uei FK
        string office_id FK
    }
    NOTICE {
        string notice_id PK
        string opportunity_id FK
        string solicitation_number
        string awardee_uei FK
    }
    FORECAST {
        int id PK
        string organization_id FK
        string naics_code FK
    }
    GRANT_OPPORTUNITY {
        int grant_id PK "Grants.gov opportunity"
        string opportunity_number
        string cfda_numbers FK "cfda_numbers[].number"
        string organization_id FK
    }
    ASSISTANCE_LISTING {
        string number PK "CFDA number"
        string title
    }
    ASSISTANCE_AWARD {
        string key PK "grants, loans, direct payments, other"
        string fain
        string cfda_number FK
        string funding_opportunity_number FK
        string recipient_uei FK "recipient.uei"
    }
    SUBGRANT {
        string key PK "SAM.gov report UUID"
        string award_key FK
        string prime_awardee_uei FK
        string recipient_uei FK
    }
    SBIR_SOLICITATION {
        string solicitation_id PK
        string solicitation_number
    }
    SBIR_TOPIC {
        string topic_id PK
        string solicitation_number FK
        string opportunity_id FK "opportunity.opportunity_id"
        string grant_id FK "grant.grant_id"
    }
    SLED_OPPORTUNITY {
        string opportunity_id PK
        string state
        string solicitation_number
    }
    SLED_REVISION {
        string opportunity_id FK "_meta.parent_key"
        int sequence
    }
    SLED_FORECAST {
        string forecast_id PK
        string state
    }
    DIBBS_RFQ {
        string uuid PK
        string solicitation
        string nsn
    }
    DIBBS_RFP {
        string uuid PK
        string solicitation
    }
    DIBBS_AWARD {
        string uuid PK "one row per line item"
        string solicitation FK
        string awardee_cage FK
    }
    EBUY_REQUEST {
        string rfq_id PK
        string sin FK
        string organization_id FK "organization.organization_id"
    }
    ENTITY {
        string uei PK
        string cage_code
    }

    OPPORTUNITY ||--o{ NOTICE : "notices"
    OPPORTUNITY ||--o{ SBIR_TOPIC : "funds"
    GRANT_OPPORTUNITY ||--o{ SBIR_TOPIC : "funds"
    SBIR_SOLICITATION ||--o{ SBIR_TOPIC : "contains"
    ASSISTANCE_LISTING ||--o{ ASSISTANCE_AWARD : "program"
    ASSISTANCE_LISTING ||--o{ GRANT_OPPORTUNITY : "program"
    GRANT_OPPORTUNITY ||--o{ ASSISTANCE_AWARD : "awarded as"
    ASSISTANCE_AWARD ||--o{ SUBGRANT : "subgrants"
    ENTITY ||--o{ ASSISTANCE_AWARD : "receives"
    ENTITY ||--o{ SUBGRANT : "receives"
    ENTITY ||--o{ OPPORTUNITY : "awarded"
    SLED_OPPORTUNITY ||--o{ SLED_REVISION : "fan-out"
    DIBBS_RFQ ||--o{ DIBBS_AWARD : "solicitation"
    DIBBS_RFP ||--o{ DIBBS_AWARD : "solicitation"
    ENTITY ||--o{ DIBBS_AWARD : "cage_code"
```

### Organizations, budget, legal and reference codes

```mermaid
erDiagram
    ORGANIZATION {
        int fh_key PK
        string organization_id
        string parent_fh_key FK
        string cgac
        string agency_code
        string office_code
        int level
    }
    BUDGET_ACCOUNT {
        int id PK
        string federal_account_symbol
        int fiscal_year
        string organization_id FK
    }
    BUDGET_QUARTER {
        int account_id FK "_meta.parent_key"
    }
    BUDGET_RECIPIENT {
        int account_id FK "_meta.parent_key"
    }
    ITDASHBOARD_INVESTMENT {
        string uii PK
        string organization_id FK
    }
    PROTEST {
        string case_id PK
        string solicitation_number FK
        string protester_uei FK "resolved_protester.uei"
        string agency_key FK "resolved_agency.key"
    }
    CONTRACT_APPEAL {
        string uuid PK
        string board
        string docket_numbers
    }
    FEDERAL_REGISTER_DOCUMENT {
        string uuid PK
        string document_number
        string agencies "agency names"
    }
    NAICS {
        string code PK
    }
    PSC {
        string code PK
        string parent FK
    }
    BUSINESS_TYPE {
        string code PK
    }
    MAS_SIN {
        string sin PK
        string psc_code FK
    }
    ENTITY {
        string uei PK
        string business_types FK "business_types[].code"
        string primary_naics FK
    }
    CONTRACT {
        string key PK
        string awarding_org_id FK
    }

    ORGANIZATION ||--o{ ORGANIZATION : "parent of"
    ORGANIZATION ||--o{ BUDGET_ACCOUNT : "owns"
    ORGANIZATION ||--o{ ITDASHBOARD_INVESTMENT : "runs"
    ORGANIZATION ||--o{ CONTRACT : "awards and funds"
    BUDGET_ACCOUNT ||--o{ BUDGET_QUARTER : "fan-out"
    BUDGET_ACCOUNT ||--o{ BUDGET_RECIPIENT : "fan-out"
    ENTITY ||--o{ PROTEST : "protests"
    BUSINESS_TYPE ||--o{ ENTITY : "classifies"
    NAICS ||--o{ ENTITY : "primary industry"
    NAICS ||--o{ CONTRACT : "industry"
    PSC ||--o{ CONTRACT : "product or service"
    PSC ||--o{ MAS_SIN : "maps to"
```

## Relationships

How to join the datasets. "Child" holds the field; "parent" holds the key it points at.

| Child dataset | Child field | Parent dataset | Parent key | Notes |
| --- | --- | --- | --- | --- |
| contracts | `recipient.uei` | entities | `uei` | Also on idvs, otas, otidvs, gsa_elibrary_contracts |
| contracts | `parent_award.key` | idvs | `key` | Orders under an IDV |
| idvs | `parent_award.key` | idvs | `key` | Child IDVs |
| otas | `parent_award.key` | otidvs | `key` | Orders under an OT IDV |
| contracts | `vehicle.uuid` | vehicles | `uuid` | idvs carry `vehicle_uuid` directly |
| vehicle_awardees | `_meta.parent_key` | vehicles | `uuid` | Each row is an IDV on the vehicle |
| subawards | `award_key` | contracts | `key` | `prime_awardee_uei` and `recipient_uei` link to entities |
| contracts, idvs, otas, otidvs, subawards | `awarding_office.organization_id`, `funding_office.organization_id` | organizations | `organization_id` | Also `agency_code`, `office_code` |
| forecasts, grants, vehicles, exclusions, itdashboard, budget_accounts, ebuy_requests | `organization_id` or `organization.organization_id` | organizations | `organization_id` | |
| organizations | `parent_fh_key` | organizations | `fh_key` | Department, agency, office tree; `l1_fh_key`…`l8_fh_key` give each level |
| contracts, idvs, forecasts | `naics_code` | naics | `code` | `naics` is also embedded as `{code, description}` |
| contracts, idvs, otas, mas_sins | `psc_code` | psc | `code` | |
| entities | `business_types[].code` | business_types | `code` | |
| gsa_elibrary_contracts | `idv.key` | idvs | `key` | `sins` lists MAS SINs |
| gsa_elibrary_contracts, ebuy_requests | `sins`, `sin` | mas_sins | `sin` | |
| exclusions | `uei` | entities | `uei` | Records in force today: `is_currently_excluded` |
| notices | `opportunity_id` | opportunities | `opportunity_id` | `opportunities.latest_notice_id` points back |
| opportunities, notices | `awardee_uei` | entities | `uei` | |
| protests | `solicitation_number` | opportunities | `solicitation_number` | `resolved_protester.uei` links to entities |
| sbir_topics | `solicitation_number`, `opportunity.opportunity_id`, `grant.grant_id` | sbir_solicitations, opportunities, grants | | |
| assistance_* awards | `cfda_number` | assistance_listings | `number` | `recipient.uei` links to entities |
| assistance_* awards | `funding_opportunity_number` | grants | `opportunity_number` | Grants.gov opportunity the award came from |
| grants | `cfda_numbers[].number` | assistance_listings | `number` | |
| assistance_subgrants | `award_key` | assistance_* awards | `key` | `prime_awardee_uei`, `recipient_uei` link to entities |
| dibbs_awards | `solicitation` | dibbs_rfqs, dibbs_rfps | `solicitation` | `awardee_cage` links to `entities.cage_code` |
| sled_opportunity_revisions | `_meta.parent_key` | sled_opportunities | `opportunity_id` | |
| budget_account_quarters, budget_account_recipients | `_meta.parent_key` | budget_accounts | `id` | |
| award_announcements | `piids[]`, `award_uuids[]` | contracts | `piid`, `key` | `awardees[].uei` is often null on official rows |

## Load dependencies

Only fan-outs truly depend on another dataset at load time: they read the parent's latest finished run for
the keys to call. Everything else loads on its own and is joined afterwards. `run --due` runs datasets in
priority order (reference first, awards last), so parents finish before their fan-outs.

```mermaid
flowchart LR
    subgraph reference["Reference (priority 10)"]
        organizations
        naics
        psc
        business_types
        mas_sins
        assistance_listings
    end
    subgraph standalone["Loaded independently (priority 20-45)"]
        protests
        contract_appeals
        federal_register
        opportunities
        notices
        forecasts
        grants
        sbir_topics
        sbir_solicitations
        dibbs["dibbs_rfqs, dibbs_rfps, dibbs_awards"]
        sled_forecasts
        sled_coverage
        entities
        exclusions
        itdashboard
        award_announcements
        gsa_elibrary_contracts
        awards["contracts, idvs, otas, otidvs"]
        subawards
        assistance["assistance_grants, _loans, _direct_payments, _other, _subgrants"]
    end
    sled_opportunities --> sled_opportunity_revisions
    vehicles --> vehicle_awardees
    budget_accounts --> budget_account_quarters
    budget_accounts --> budget_account_recipients
    reference -. "joined at read time" .-> standalone
```

Off by default, and also fan-outs: `idv_lcats` (from idvs), `entity_lcats` and `entity_budget_flows` (from
entities), `vehicle_orders` (from vehicles).

## Simple layout per dataset

| Dataset | Key | Grain (one row per…) | Links out | Embedded objects and lists |
| --- | --- | --- | --- | --- |
| organizations | `fh_key` | federal department, agency or office | `parent_fh_key`, `organization_id` | `agency`, `department`, `ancestors[]`, `parent` |
| naics | `code` | NAICS code | | `size_standards` |
| psc | `code` | product or service code | `parent` | `current`, `historical[]` |
| business_types | `code` | SAM business type | | |
| mas_sins | `sin` | MAS Special Item Number | `psc_code` | |
| assistance_listings | `number` | CFDA program | | |
| entities | `uei` | registered vendor or recipient | `business_types[]`, `primary_naics` | addresses, owners, `naics_codes[]`, `sba_business_types[]`, `federal_obligations`, `workforce` |
| exclusions | `exclusion_key` | debarment or suspension | `uei`, `organization_id` | `organization` |
| contracts | `key` | definitive contract or order | `recipient.uei`, `parent_award.key`, `vehicle.uuid`, office `organization_id` | `transactions[]`, `obligations_by_fiscal_year[]`, `competition`, `place_of_performance`, `officers`, code objects |
| idvs | `key` | IDV (GWAC, IDIQ, BPA, …) | `recipient.uei`, `parent_award.key`, `vehicle_uuid`, `gsa_elibrary` | `transactions[]`, `obligations_by_fiscal_year[]`, `competition`, code objects |
| otas | `key` | other transaction agreement | `recipient.uei`, `parent_award.key` | `transactions[]`, `obligations_by_fiscal_year[]` |
| otidvs | `key` | other transaction IDV | `recipient.uei` | `transactions[]`, `obligations_by_fiscal_year[]` |
| subawards | `key` | subcontract report | `award_key`, `prime_awardee_uei`, `recipient_uei` | `prime_recipient`, `subaward_recipient`, `subaward_details`, `highly_compensated_officers[]` |
| vehicles | `uuid` | solicitation-level contract vehicle | `opportunity_id`, `organization_id` | `competition_details`, `metrics`, code objects |
| vehicle_awardees | none | IDV on a vehicle | `_meta.parent_key` → vehicles | IDV fields (API default shape) |
| gsa_elibrary_contracts | `uuid` | GSA schedule contract | `uei`, `idv.key`, `sins` | `recipient`, `idv` |
| assistance_grants, _loans, _direct_payments, _other | `key` | financial assistance award | `cfda_number`, `recipient.uei`, `funding_opportunity_number` | `transactions[]`, `listings[]`, `obligations_by_fiscal_year[]`, `recipient_address`, offices |
| assistance_subgrants | `key` | subgrant report | `award_key`, `prime_awardee_uei`, `recipient_uei` | |
| opportunities | `opportunity_id` | SAM.gov opportunity (all its notices) | `latest_notice_id`, `awardee_uei` | `latest_notice`, `awards[]`, `attachments`, contacts, office |
| notices | `notice_id` | one SAM.gov notice or amendment | `opportunity_id`, `awardee_uei` | `attachments[]`, contacts, `place_of_performance` |
| forecasts | `id` | forecast opportunity | `organization_id`, `naics_code` | `display`, `organization` |
| grants | `grant_id` | Grants.gov funding opportunity | `cfda_numbers[]`, `organization_id` | `funding_details`, `important_dates`, `attachments[]` |
| sbir_topics | `topic_id` | SBIR/STTR topic | `solicitation_number`, `opportunity`, `grant` | `solicitation`, `organization` |
| sbir_solicitations | `solicitation_id` | SBIR/STTR solicitation cycle | | `documents[]` |
| dibbs_rfqs, dibbs_rfps | `uuid` | DLA DIBBS RFQ or RFP | `solicitation`, `nsn` | `organization` |
| dibbs_awards | `uuid` | award line item (never sum `total_contract_price` across rows) | `solicitation`, `awardee_cage` | `awardee`, `organization` |
| sled_opportunities | `opportunity_id` | state or local solicitation | `state` | `attachments[]`, `contact`, `meta` |
| sled_opportunity_revisions | none | revision of a SLED opportunity | `_meta.parent_key` → sled_opportunities | `changes`, `changed_fields` |
| sled_forecasts | `forecast_id` | state or local forecast | `state` | `estimated_value`, `contact` |
| sled_coverage | none | one coverage summary object | | |
| ebuy_requests (off) | `rfq_id` | GSA eBuy request | `sin`, `contract_number` | `attachments[]`, `organization` |
| protests | `case_id` | bid protest case | `solicitation_number`, `resolved_protester.uei` | `dockets[]`, `decisions[]` |
| contract_appeals | `uuid` | CBCA or ASBCA decision | | |
| federal_register | `uuid` | Federal Register document | `agencies` | |
| award_announcements | `uuid` | award announcement | `piids[]`, `award_uuids[]`, `awardees[].uei` | `awardees[]`, `organization`, `corrections[]` |
| itdashboard | `uii` | IT investment | `organization_id` | `details`, `funding` |
| budget_accounts | `id` | federal account in a fiscal year | `organization_id`, `federal_account_symbol` | `appendix`, `narratives[]` |
| budget_account_quarters | none | quarter of an account | `_meta.parent_key` → budget_accounts | |
| budget_account_recipients | none | recipient of an account's money | `_meta.parent_key` → budget_accounts | |

## Field reference

Generated from tango-python 1.21.0 and `config/` by `scripts/field_reference.py`.

<details><summary><b>assistance_listings</b> &middot; <code>/api/assistance_listings/</code> &middot; key <code>number</code> &middot; 8 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `applicant_eligibility` | str | |
| `archived_date` | date | |
| `benefit_eligibility` | str | |
| `number` | Decimal | |
| `objectives` | str | |
| `popular_name` | str | |
| `published_date` | date | |
| `title` | str | |

</details>

<details><summary><b>business_types</b> &middot; <code>/api/business_types/</code> &middot; key <code>code</code> &middot; 2 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `code` | int | |
| `name` | str | |

</details>

<details><summary><b>mas_sins</b> &middot; <code>/api/mas_sins/</code> &middot; key <code>sin</code> &middot; 15 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `description` | str | |
| `expiration_date` | str | |
| `large_category_code` | str | |
| `large_category_name` | str | |
| `naics_codes` | list of int | |
| `olm` | bool | |
| `psc_code` | int | |
| `service_comm_code` | str | |
| `set_aside_code` | str | |
| `sin` | int | |
| `state_local` | bool | |
| `sub_category_code` | str | |
| `sub_category_name` | str | |
| `tdr` | bool | |
| `title` | str | |

</details>

<details><summary><b>naics</b> &middot; <code>/api/naics/</code> &middot; key <code>code</code> &middot; 3 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `code` | int | |
| `description` | str | |
| `size_standards` | SizeStandards | `employee_limit`, `revenue_limit` |

Left out of the shape: `federal_obligations`.

</details>

<details><summary><b>organizations</b> &middot; <code>/api/organizations/</code> &middot; key <code>fh_key</code> &middot; 44 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `aac_code` | str | |
| `agency` | Agency | `abbreviation`, `code`, `department`, `name` |
| `agency_code` | str | |
| `agency_name` | str | |
| `ancestors` | list of Ancestors | `fh_key`, `level`, `name`, `short_name` |
| `canonical_code` | str | |
| `cgac` | int | |
| `code` | int | |
| `department` | Agency | `abbreviation`, `code`, `department`, `name` |
| `department_code` | int | |
| `department_name` | str | |
| `description` | str | |
| `end_date` | str | |
| `fh_key` | str | |
| `fpds_code` | int | |
| `fpds_org_id` | int | |
| `full_parent_path_name` | str | |
| `is_active` | bool | |
| `key` | str | |
| `l1_fh_key` | int | |
| `l2_fh_key` | int | |
| `l3_fh_key` | int | |
| `l4_fh_key` | str | |
| `l5_fh_key` | str | |
| `l6_fh_key` | str | |
| `l7_fh_key` | str | |
| `l8_fh_key` | str | |
| `level` | int | |
| `logo` | str | |
| `mod_status` | str | |
| `name` | str | |
| `obligation_rank` | str | |
| `obligations` | Decimal | |
| `office_code` | str | |
| `office_name` | str | |
| `organization_id` | str | |
| `parent` | Children | `cgac`, `code`, `fh_key`, `is_active`, `key`, `level`, `name`, `short_name`, `type` |
| `parent_fh_key` | int | |
| `short_name` | str | |
| `start_date` | datetime | |
| `summary` | str | |
| `total_obligations` | Decimal | |
| `tree_obligations` | Decimal | |
| `type` | str | |

Left out of the shape: `children`, `budget_appropriation`, `budget_spending`.

</details>

<details><summary><b>psc</b> &middot; <code>/api/psc/</code> &middot; key <code>code</code> &middot; 9 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `category` | str | |
| `code` | int | |
| `current` | Current | `active`, `description`, `end_date`, `excludes`, `includes`, `name`, `start_date` |
| `historical` | list of Historical | `active`, `description`, `end_date`, `excludes`, `includes`, `name`, `start_date` |
| `level_1_category` | str | |
| `level_1_category_code` | int | |
| `level_2_category` | str | |
| `level_2_category_code` | Decimal | |
| `parent` | str | |

</details>

<details><summary><b>contract_appeals</b> &middot; <code>/api/contract_appeals/</code> &middot; key <code>uuid</code> &middot; 20 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `appellant` | str | |
| `board` | str | |
| `decision_date` | date | |
| `decision_date_raw` | str | |
| `decision_date_repaired` | bool | |
| `decision_type` | str | |
| `decision_type_raw` | str | |
| `docket_numbers` | list of str | |
| `docket_raw` | str | |
| `docket_source` | str | |
| `document_id` | str | |
| `first_listed_at` | datetime | |
| `judge` | str | |
| `listed` | bool | |
| `listing_url` | str | |
| `listing_year` | int | |
| `text_char_count` | int | |
| `text_status` | str | |
| `url` | str | |
| `uuid` | str | |

Left out of the shape: `decision_text`.

</details>

<details><summary><b>federal_register</b> &middot; <code>/api/federal_register/</code> &middot; key <code>uuid</code> &middot; 43 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `abstract` | str | |
| `action` | str | |
| `agencies` | list of dict | |
| `body_html_url` | str | |
| `cfr_references` | list of dict | |
| `citation` | str | |
| `comment_url` | str | |
| `comments_close_on` | date | |
| `correction_of` | str | |
| `corrections` | list of str | |
| `dates` | str | |
| `disposition_notes` | str | |
| `docket_ids` | list of str | |
| `dockets` | list of dict | |
| `document_number` | str | |
| `effective_on` | date | |
| `end_page` | int | |
| `executive_order_notes` | str | |
| `executive_order_number` | str | |
| `html_url` | str | |
| `not_received_for_publication` | str | |
| `page_length` | int | |
| `pdf_url` | str | |
| `presidential_document_number` | str | |
| `proclamation_number` | str | |
| `public_inspection_pdf_url` | str | |
| `publication_date` | date | |
| `raw_text_url` | str | |
| `regulation_id_number_info` | dict | |
| `regulation_id_numbers` | list of str | |
| `regulations_dot_gov_info` | dict | |
| `regulations_dot_gov_url` | str | |
| `significant` | bool | |
| `signing_date` | date | |
| `start_page` | int | |
| `subtype` | str | |
| `title` | str | |
| `toc_doc` | str | |
| `toc_subject` | str | |
| `topics` | list of str | |
| `type` | str | |
| `uuid` | str | |
| `volume` | int | |

Left out of the shape: `full_text`.

</details>

<details><summary><b>protests</b> &middot; <code>/api/protests/</code> &middot; key <code>case_id</code> &middot; 26 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `agency` | str | |
| `case_id` | str | |
| `case_number` | str | |
| `case_type` | str | |
| `challenged_party` | str | |
| `decision_date` | datetime | |
| `decision_url` | str | |
| `decisions` | list of Decisions | `courtlistener_url`, `decision_date`, `document_type`, `document_url`, `judges`, `outcome`, `title` |
| `digest` | str | |
| `docket_url` | str | |
| `dockets` | list of ProtestDocket | `agency`, `case_number`, `case_type`, `challenged_party`, `decision_date`, `decision_text`, `decision_url`, `digest`, `docket_number`, `docket_url`, `due_date`, `filed_date`, `judge`, `naics_code`, `organization`, `outcome`, `outcome_reason`, `posted_date`, `protester`, `size_standard`, `solicitation_number`, `source_system`, `title` |
| `due_date` | datetime | |
| `filed_date` | datetime | |
| `judge` | str | |
| `naics_code` | str | |
| `organization` | OrganizationOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `outcome` | str | |
| `outcome_reason` | str | |
| `posted_date` | datetime | |
| `protester` | str | |
| `resolved_agency` | ResolvedAgency | `key`, `match_confidence`, `name`, `rationale` |
| `resolved_protester` | ResolvedProtester | `match_confidence`, `name`, `rationale`, `uei` |
| `size_standard` | str | |
| `solicitation_number` | str | |
| `source_system` | str | |
| `title` | str | |

Left out of the shape: `decision_text`.

</details>

<details><summary><b>dibbs_awards</b> &middot; <code>/api/dibbs/awards/</code> &middot; key <code>uuid</code> &middot; 17 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `award_date` | date | |
| `award_number` | str | |
| `awardee` | Awardee | `cage_code`, `legal_business_name`, `uei` |
| `awardee_cage` | int | |
| `delivery_order_counter` | int | |
| `delivery_order_number` | int | |
| `last_mod_posting_date` | date | |
| `nomenclature` | str | |
| `nsn` | str | |
| `organization` | Organization | `aac_code`, `agency`, `agency_code`, `agency_name`, `ancestors`, `budget_appropriation`, `budget_spending`, `canonical_code`, `cgac`, `children`, `code`, `department`, `department_code`, `department_name`, `description`, `end_date`, `fh_key`, `fpds_code`, `fpds_org_id`, `full_parent_path_name`, `is_active`, `key`, `l1_fh_key`, `l2_fh_key`, `l3_fh_key`, `l4_fh_key`, `l5_fh_key`, `l6_fh_key`, `l7_fh_key`, `l8_fh_key`, `level`, `logo`, `mod_status`, `name`, `obligation_rank`, `obligations`, `office_code`, `office_name`, `organization_id`, `parent`, `parent_fh_key`, `short_name`, `start_date`, `summary`, `total_obligations`, `tree_obligations`, `type` |
| `part_number` | str | |
| `posted_date` | date | |
| `purchase_request` | str | |
| `solicitation` | str | |
| `total_contract_price` | Decimal | |
| `total_contract_price_text` | str | |
| `uuid` | str | |

</details>

<details><summary><b>dibbs_rfps</b> &middot; <code>/api/dibbs/rfps/</code> &middot; key <code>uuid</code> &middot; 12 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `buyer_code` | str | |
| `closes_date` | date | |
| `document_url` | str | |
| `is_open` | bool | |
| `issued_date` | date | |
| `nomenclature` | str | |
| `nsn` | str | |
| `organization` | Organization | `aac_code`, `agency`, `agency_code`, `agency_name`, `ancestors`, `budget_appropriation`, `budget_spending`, `canonical_code`, `cgac`, `children`, `code`, `department`, `department_code`, `department_name`, `description`, `end_date`, `fh_key`, `fpds_code`, `fpds_org_id`, `full_parent_path_name`, `is_active`, `key`, `l1_fh_key`, `l2_fh_key`, `l3_fh_key`, `l4_fh_key`, `l5_fh_key`, `l6_fh_key`, `l7_fh_key`, `l8_fh_key`, `level`, `logo`, `mod_status`, `name`, `obligation_rank`, `obligations`, `office_code`, `office_name`, `organization_id`, `parent`, `parent_fh_key`, `short_name`, `start_date`, `summary`, `total_obligations`, `tree_obligations`, `type` |
| `part_number` | str | |
| `solicitation` | str | |
| `tech_docs_url` | str | |
| `uuid` | str | |

</details>

<details><summary><b>dibbs_rfqs</b> &middot; <code>/api/dibbs/rfqs/</code> &middot; key <code>uuid</code> &middot; 16 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `document_url` | str | |
| `is_open` | bool | |
| `issue_date` | date | |
| `nomenclature` | str | |
| `nsn` | str | |
| `organization` | Organization | `aac_code`, `agency`, `agency_code`, `agency_name`, `ancestors`, `budget_appropriation`, `budget_spending`, `canonical_code`, `cgac`, `children`, `code`, `department`, `department_code`, `department_name`, `description`, `end_date`, `fh_key`, `fpds_code`, `fpds_org_id`, `full_parent_path_name`, `is_active`, `key`, `l1_fh_key`, `l2_fh_key`, `l3_fh_key`, `l4_fh_key`, `l5_fh_key`, `l6_fh_key`, `l7_fh_key`, `l8_fh_key`, `level`, `logo`, `mod_status`, `name`, `obligation_rank`, `obligations`, `office_code`, `office_name`, `organization_id`, `parent`, `parent_fh_key`, `short_name`, `start_date`, `summary`, `total_obligations`, `tree_obligations`, `type` |
| `part_number` | str | |
| `purchase_request` | str | |
| `quantity` | int | |
| `return_by_date` | date | |
| `set_aside` | str | |
| `solicitation` | str | |
| `solicitation_formatted` | str | |
| `status_code` | str | |
| `unit_of_issue` | str | |
| `uuid` | str | |

</details>

<details><summary><b>ebuy_requests</b> &middot; <code>/api/ebuy/requests/</code> &middot; key <code>rfq_id</code> &middot; 47 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `addresses` | list of dict | |
| `amendment_count` | int | |
| `amendments` | list of dict | |
| `attachment_count` | int | |
| `attachments` | list of EbuyAttachment | `doc_name`, `doc_path`, `doc_seq_num`, `doc_session_date`, `doc_type`, `extracted_text`, `is_link` |
| `award_method` | str | |
| `buyer_agency` | str | |
| `buyer_agency_code` | str | |
| `buyer_email` | str | |
| `buyer_name` | str | |
| `buyer_user_id` | str | |
| `cancel_date` | datetime | |
| `close_date` | datetime | |
| `commercial_type` | str | |
| `contract_type` | str | |
| `description` | str | |
| `detail_fetched` | bool | |
| `first_seen` | datetime | |
| `follow_on` | bool | |
| `issue_date` | datetime | |
| `last_mod_date` | datetime | |
| `last_seen` | datetime | |
| `line_items` | list of dict | |
| `link_count` | int | |
| `mod_version` | int | |
| `oco_aac` | str | |
| `oco_agency` | str | |
| `oco_name` | str | |
| `oco_phone` | str | |
| `oco_title` | str | |
| `ocs_aac` | str | |
| `ocs_agency` | str | |
| `ocs_name` | str | |
| `ocs_phone` | str | |
| `ocs_title` | str | |
| `organization` | OrganizationOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `pop_end_date` | datetime | |
| `pop_start_date` | datetime | |
| `qa_document_count` | int | |
| `reference_number` | str | |
| `request_type` | str | |
| `rfq_id` | str | |
| `schedule` | str | |
| `sin` | str | |
| `source_sought` | bool | |
| `status` | str | |
| `title` | str | |

</details>

<details><summary><b>forecasts</b> &middot; <code>/api/forecasts/</code> &middot; key <code>id</code> &middot; 23 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `agency` | str | |
| `anticipated_award_date` | date | |
| `contract_vehicle` | str | |
| `created` | datetime | |
| `description` | str | |
| `display` | Display | `agency`, `anticipated_award_date`, `contract_vehicle`, `description`, `estimated_period`, `fiscal_year`, `naics_code`, `place_of_performance`, `primary_contact`, `set_aside`, `status`, `title` |
| `estimated_period` | str | |
| `external_id` | str | |
| `fiscal_year` | int | |
| `id` | int | |
| `is_active` | bool | |
| `modified` | datetime | |
| `naics` | CodeDescription | `code`, `description` |
| `naics_code` | str | |
| `organization` | OrganizationOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `organization_id` | str | |
| `place_of_performance` | str | |
| `primary_contact` | str | |
| `raw_data` | dict | |
| `set_aside` | str | |
| `source_system` | str | |
| `status` | str | |
| `title` | str | |

</details>

<details><summary><b>grants</b> &middot; <code>/api/grants/</code> &middot; key <code>grant_id</code> &middot; 25 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `additional_info` | AdditionalInfo | `description`, `link` |
| `agency_code` | str | |
| `applicant_eligibility_description` | str | |
| `applicant_types` | list of CodeDescription | `code`, `description` |
| `attachments` | list of GrantAttachment | `attachment_id`, `mime_type`, `name`, `posted_date`, `resource_id`, `type`, `url` |
| `category` | CodeDescription | `code`, `description` |
| `cfda_numbers` | list of CFDANumber | `number`, `title` |
| `description` | str | |
| `forecast` | str | |
| `funding_activity_category_description` | str | |
| `funding_categories` | list of CodeDescription | `code`, `description` |
| `funding_details` | FundingDetails | `award_ceiling`, `award_floor`, `estimated_total_funding`, `expected_number_of_awards` |
| `funding_instruments` | list of CodeDescription | `code`, `description` |
| `grant_id` | str | |
| `grantor_contact` | GrantorContact | `email`, `name`, `phone` |
| `important_dates` | ImportantDates | `estimated_application_response_date`, `estimated_application_response_date_description`, `estimated_project_start_date`, `estimated_synopsis_post_date`, `posted_date`, `response_date`, `response_date_description` |
| `last_updated` | datetime | |
| `opportunity_history` | str | |
| `opportunity_number` | str | |
| `organization` | OrganizationOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `organization_id` | str | |
| `response_date` | date | |
| `status` | CodeDescription | `code`, `description` |
| `synopsis` | str | |
| `title` | str | |

</details>

<details><summary><b>notices</b> &middot; <code>/api/notices/</code> &middot; key <code>notice_id</code> &middot; 31 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `active` | bool | |
| `address` | Address | `city`, `country`, `state`, `zip` |
| `archive` | Archive | `date`, `type` |
| `attachment_count` | int | |
| `attachments` | list of Attachments | `attachment_id`, `doc_role`, `doc_role_alt`, `extracted_text`, `extraction_status`, `file_size`, `mime_type`, `name`, `posted_date`, `resource_id`, `type`, `url` |
| `award_amount` | str | |
| `award_date` | date | |
| `award_number` | str | |
| `awardee` | str | |
| `awardee_uei` | str | |
| `description` | str | |
| `file_count` | int | |
| `last_updated` | datetime | |
| `link_count` | int | |
| `meta` | Meta | `link`, `notice_type`, `parent_notice_id`, `related_notice_id` |
| `naics` | CodeDescription | `code`, `description` |
| `naics_code` | str | |
| `notice_id` | str | |
| `office` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `opportunity_id` | str | |
| `place_of_performance` | PlaceOfPerformance3 | `city`, `country`, `state`, `street_address`, `zip` |
| `posted_date` | datetime | |
| `primary_contact` | PrimaryContact | `email`, `fax`, `full_name`, `phone`, `title` |
| `psc` | CodeDescription | `code`, `description` |
| `psc_code` | str | |
| `response_deadline` | datetime | |
| `sam_url` | str | |
| `secondary_contact` | PrimaryContact | `email`, `fax`, `full_name`, `phone`, `title` |
| `set_aside` | CodeDescription | `code`, `description` |
| `solicitation_number` | str | |
| `title` | str | |

Left out of the shape: `opportunity`.

</details>

<details><summary><b>opportunities</b> &middot; <code>/api/opportunities/</code> &middot; key <code>opportunity_id</code> &middot; 39 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `active` | bool | |
| `agency` | Agency2 | `abbreviation`, `code`, `name` |
| `agency_id` | str | |
| `archive_date` | date | |
| `attachments` | Attachments5 | `attachment_id`, `doc_role`, `doc_role_alt`, `extracted_text`, `extraction_status`, `file_size`, `mime_type`, `name`, `posted_date`, `resource_id`, `type`, `url` |
| `award_amount` | str | |
| `award_count` | int | |
| `award_date` | date | |
| `award_number` | str | |
| `awarded` | bool | |
| `awardee` | str | |
| `awardee_uei` | str | |
| `awards` | list of Awards2 | `award_amount`, `award_date`, `award_number`, `awardee`, `awardee_uei`, `notice_id`, `opportunity_id` |
| `department` | Department2 | `abbreviation`, `cgac`, `code`, `congressional_justification`, `description`, `name`, `website` |
| `department_id` | str | |
| `description` | str | |
| `first_notice_date` | datetime | |
| `last_notice_date` | datetime | |
| `latest_notice` | LatestNotice | `link`, `notice_id` |
| `latest_notice_id` | str | |
| `link` | str | |
| `meta` | Meta2 | `attachments_count`, `files_count`, `links_count`, `notice_type`, `notices_count` |
| `naics` | CodeDescription | `code`, `description` |
| `naics_code` | int | |
| `office` | Office | `agency`, `agency_code`, `agency_name`, `code`, `department`, `department_code`, `department_name`, `name`, `office_code`, `office_name`, `organization_id` |
| `office_id` | str | |
| `opportunity_id` | str | |
| `place_of_performance` | PlaceOfPerformance3 | `city`, `country`, `state`, `street_address`, `zip` |
| `primary_contact` | Contact | `email`, `fax`, `full_name`, `phone`, `title` |
| `psc` | CodeDescription | `code`, `description` |
| `psc_code` | str | |
| `response_deadline` | datetime | |
| `sam_url` | str | |
| `secondary_contact` | PrimaryContact | `email`, `fax`, `full_name`, `phone`, `title` |
| `set_aside` | CodeDescription | `code`, `description` |
| `snippet` | str | |
| `solicitation_number` | str | |
| `solicitation_opportunity_id` | str | |
| `title` | str | |

Left out of the shape: `notice_history`.

</details>

<details><summary><b>sbir_solicitations</b> &middot; <code>/api/sbir/solicitations/</code> &middot; key <code>solicitation_id</code> &middot; 17 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `activity` | str | |
| `cycle` | str | |
| `cycle_name` | str | |
| `documents` | list of Documents | `cycle_name`, `document_id`, `extraction_status`, `file_size`, `filename`, `n_chars`, `n_pages`, `s3_key` |
| `end_date` | date | |
| `organization` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `out_of_cycle` | bool | |
| `program` | str | |
| `sol_download_url` | str | |
| `solicitation_cycle_id` | int | |
| `solicitation_id` | str | |
| `solicitation_number` | Decimal | |
| `solicitation_status` | str | |
| `source_last_updated` | datetime | |
| `start_date` | date | |
| `title` | str | |
| `year` | int | |

Left out of the shape: `topics`.

</details>

<details><summary><b>sbir_topics</b> &middot; <code>/api/sbir/topics/</code> &middot; key <code>topic_id</code> &middot; 24 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `activity` | str | |
| `agency` | str | |
| `close_date` | date | |
| `cycle_name` | str | |
| `description` | str | |
| `doc_source` | str | |
| `due_dates_text` | str | |
| `grant` | Grant | `additional_info`, `agency_code`, `applicant_eligibility_description`, `applicant_types`, `attachments`, `category`, `cfda_numbers`, `description`, `forecast`, `funding_activity_category_description`, `funding_categories`, `funding_details`, `funding_instruments`, `grant_id`, `grantor_contact`, `important_dates`, `last_updated`, `opportunity_history`, `opportunity_number`, `organization`, `organization_id`, `response_date`, `status`, `synopsis`, `title` |
| `listed_open` | bool | |
| `official_solicitation_url` | str | |
| `open_date` | date | |
| `opportunity` | Opportunity2 | `opportunity_id`, `response_deadline`, `solicitation_number`, `title` |
| `organization` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `release_date` | date | |
| `solicitation` | Solicitation | `cycle_name`, `end_date`, `out_of_cycle`, `program`, `solicitation_id`, `solicitation_number`, `solicitation_status`, `start_date`, `title`, `year` |
| `solicitation_number` | Decimal | |
| `solicitation_status` | str | |
| `source_last_updated` | datetime | |
| `title` | str | |
| `topic_id` | str | |
| `topic_node_id` | int | |
| `topic_number` | int | |
| `topic_url` | str | |
| `year` | int | |

</details>

<details><summary><b>sled_forecasts</b> &middot; <code>/api/sled/forecasts/</code> &middot; key <code>forecast_id</code> &middot; 24 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `agency` | str | |
| `contact` | GrantorContact | `email`, `name`, `phone` |
| `contract_number` | str | |
| `contract_term` | str | |
| `delivery_location` | str | |
| `description` | str | |
| `estimated_advertisement_date` | datetime | |
| `estimated_advertisement_raw` | str | |
| `estimated_value` | EstimatedValue | `max`, `min`, `raw` |
| `first_seen_at` | datetime | |
| `forecast_id` | str | |
| `has_documents` | bool | |
| `incumbent_name` | str | |
| `last_seen_at` | datetime | |
| `mbe_dbe_goal` | str | |
| `modified` | datetime | |
| `organization` | Organization3 | `agency`, `level`, `state` |
| `procurement_category` | str | |
| `procurement_method` | str | |
| `raw` | dict | |
| `source_status` | str | |
| `source_url` | str | |
| `state` | str | |
| `title` | str | |

</details>

<details><summary><b>sled_opportunities</b> &middot; <code>/api/sled/opportunities/</code> &middot; key <code>opportunity_id</code> &middot; 32 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `agency` | str | |
| `attachments` | list of Attachments3 | `char_count`, `checksum`, `download_status`, `extension`, `extracted_text`, `extraction_status`, `first_seen_at`, `is_contested`, `is_generated_summary`, `mime_type`, `name`, `pages`, `size_bytes`, `word_count` |
| `bid_opening_date` | datetime | |
| `bid_opening_raw` | str | |
| `category_codes` | list of dict | |
| `contact` | GrantorContact | `email`, `name`, `phone` |
| `delisted_at` | datetime | |
| `description` | str | |
| `first_seen_at` | datetime | |
| `has_documents` | bool | |
| `jurisdiction` | str | |
| `last_change_seen_at` | datetime | |
| `last_seen_at` | datetime | |
| `meta` | Meta3 | `attachment_count`, `jurisdiction_declared`, `last_change_source_declared`, `last_revision_kind`, `revision_count` |
| `modified` | datetime | |
| `opportunity_id` | str | |
| `organization` | Organization3 | `agency`, `level`, `state` |
| `posted_date` | datetime | |
| `raw` | dict | |
| `response_deadline` | datetime | |
| `response_deadline_original` | datetime | |
| `snippet` | str | |
| `solicitation_number` | str | |
| `solicitation_type` | str | |
| `solicitation_type_source` | str | |
| `source_status` | str | |
| `source_url` | str | |
| `state` | str | |
| `status` | str | |
| `status_computed_at` | datetime | |
| `status_reason` | str | |
| `title` | str | |

Left out of the shape: `revisions`.

</details>

<details><summary><b>award_announcements</b> &middot; <code>/api/news/award_announcements/</code> &middot; key <code>uuid</code> &middot; 27 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `uuid` | value | |
| `source` | value | |
| `source_name` | value | |
| `source_url` | value | |
| `source_record_id` | value | |
| `published_date` | value | |
| `award_date` | value | |
| `title` | value | |
| `text` | value | |
| `amount` | value | |
| `value_kind` | value | |
| `obligated_at_award` | value | |
| `action_type` | value | |
| `announcement_type` | value | |
| `award_kind` | value | |
| `awardee_count` | value | |
| `piids` | value | |
| `award_uuids` | value | |
| `civilian` | value | |
| `component` | value | |
| `contracting_activity` | value | |
| `is_modification` | value | |
| `is_multiple_award` | value | |
| `is_withdrawn` | value | |
| `corrections` | object | |
| `awardees` | object | |
| `organization` | object | |

</details>

<details><summary><b>budget_accounts</b> &middot; <code>/api/budget/accounts/</code> &middot; key <code>id</code> &middot; 76 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `account_category` | str | |
| `account_narrative_excerpt` | str | |
| `account_title` | str | |
| `actual_vs_requested_contract` | str | |
| `actual_vs_requested_contract_capped` | str | |
| `actual_vs_requested_contract_capped_flag` | str | |
| `agency_code` | str | |
| `agency_name` | str | |
| `appendix` | Appendix | `agency_code`, `appendix_granule_id`, `appendix_pdf_url`, `federal_account_symbol`, `fiscal_year`, `has_object_classification`, `has_program_financing`, `n_program_activities`, `narrative_length`, `on_off_budget`, `request`, `subfunction_code` |
| `appendix_pdf_url` | str | |
| `apportioned` | str | |
| `apportioned_to_enacted_pct` | str | |
| `apportioned_to_enacted_pct_capped` | str | |
| `apportioned_to_enacted_pct_capped_flag` | str | |
| `assistance_obligated` | str | |
| `assistance_outlayed` | str | |
| `assistance_share_capped_flag` | str | |
| `assistance_share_of_obligated` | str | |
| `assistance_share_of_obligated_capped` | str | |
| `attribution_confidence` | str | |
| `attribution_status` | str | |
| `ba_growth_next_year` | str | |
| `ba_growth_next_year_pct` | str | |
| `bea_category` | str | |
| `bureau_name` | str | |
| `contract_obligated` | str | |
| `contract_obligated_5yr_cagr` | str | |
| `contract_obligated_estimated` | str | |
| `contract_obligated_yoy_pct` | str | |
| `contract_outlayed` | str | |
| `contract_share_capped_flag` | str | |
| `contract_share_of_obligated` | str | |
| `contract_share_of_obligated_capped` | str | |
| `created` | datetime | |
| `data_through_period` | int | |
| `enacted_ba` | str | |
| `enacted_ba_5yr_cagr` | str | |
| `enacted_ba_yoy_pct` | str | |
| `enacted_to_requested_pct` | str | |
| `enacted_to_requested_pct_capped` | str | |
| `enacted_to_requested_pct_capped_flag` | str | |
| `federal_account_symbol` | str | |
| `fiscal_year` | str | |
| `id` | str | |
| `modified` | datetime | |
| `n_contracts` | str | |
| `n_grants` | str | |
| `n_unique_contract_recipients` | str | |
| `n_unique_grant_recipients` | str | |
| `narratives` | list of Narratives | `account_code`, `account_heading`, `agency_code`, `agency_title`, `appropriations_length`, `appropriations_text`, `budget_year`, `bureau_title`, `date_issued`, `federal_account_symbol`, `fiscal_year`, `fund_type`, `granule_id`, `granule_title`, `narrative_id`, `narrative_length`, `narrative_text`, `notes`, `on_off_budget`, `source_url`, `subaccount_code`, `subfunction_code` |
| `next_year_requested_ba` | str | |
| `obligated_to_apportioned_pct` | str | |
| `obligated_to_apportioned_pct_capped` | str | |
| `obligated_to_apportioned_pct_capped_flag` | str | |
| `obligated_to_enacted_pct` | str | |
| `obligated_to_enacted_pct_capped` | str | |
| `obligated_to_enacted_pct_capped_flag` | str | |
| `obligated_total` | str | |
| `obligated_yoy_pct` | str | |
| `on_off_budget` | str | |
| `organization` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `organization_id` | str | |
| `outlayed_to_obligated_pct` | str | |
| `outlayed_to_obligated_pct_capped` | str | |
| `outlayed_to_obligated_pct_capped_flag` | str | |
| `outlayed_total` | str | |
| `requested_ba` | str | |
| `requested_contractual_services` | str | |
| `requested_personnel_share` | str | |
| `source_anomalies` | list of dict | |
| `subfunction_code` | str | |
| `top_contract_recipients` | str | |
| `top_grant_recipients` | str | |
| `unlinked_obligated` | str | |
| `unobligated_balance` | str | |
| `unobligated_pct` | str | |

</details>

<details><summary><b>entities</b> &middot; <code>/api/entities/</code> &middot; key <code>uei</code> &middot; 73 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `additional_website` | str | |
| `business_types` | CodeDescription | `code`, `description` |
| `cage_code` | str | |
| `capabilities` | str | |
| `capabilities_link` | str | |
| `congressional_district` | str | |
| `country_of_incorporation` | CodeDescription | `code`, `description` |
| `country_of_incorporation_code` | str | |
| `country_of_incorporation_desc` | str | |
| `county` | str | |
| `current_principals` | str | |
| `dba_name` | str | |
| `description` | str | |
| `display_name` | str | |
| `dodaac` | str | |
| `email_address` | str | |
| `entity_division_name` | str | |
| `entity_division_number` | str | |
| `entity_start_date` | str | |
| `entity_structure` | CodeDescription | `code`, `description` |
| `entity_structure_code` | str | |
| `entity_structure_desc` | str | |
| `entity_type` | CodeDescription | `code`, `description` |
| `entity_type_code` | str | |
| `entity_type_desc` | str | |
| `entity_url` | str | |
| `evs_source` | str | |
| `exclusion_status_flag` | str | |
| `exclusion_url` | str | |
| `federal_obligations` | FederalObligations | `active`, `total` |
| `fiscal_year_end_close_date` | str | |
| `g2x_about` | str | |
| `g2x_ai_summary` | str | |
| `g2x_employee_count` | str | |
| `highest_owner` | HighestOwner | `cage_code`, `legal_business_name`, `uei` |
| `immediate_owner` | HighestOwner | `cage_code`, `legal_business_name`, `uei` |
| `keywords` | str | |
| `last_update_date` | date | |
| `legal_business_name` | str | |
| `mailing_address` | MailingAddress | `address_line1`, `address_line2`, `city`, `country_code`, `country_name`, `county`, `county_code`, `fips_code`, `state_or_province_code`, `zip_code`, `zip_code_plus4` |
| `naics_codes` | list of NaicsCodes | `code`, `sba_small_business` |
| `naics_small_codes` | list of int | |
| `non_fed_govt_certifications` | str | |
| `organization_structure` | CodeDescription | `code`, `description` |
| `organization_structure_code` | str | |
| `organization_structure_desc` | str | |
| `physical_address` | PhysicalAddress | `address_line1`, `address_line2`, `city`, `country_code`, `country_name`, `county`, `county_code`, `fips_code`, `state_or_province_code`, `zip_code`, `zip_code_plus4` |
| `primary_naics` | str | |
| `profit_structure` | CodeDescription | `code`, `description` |
| `profit_structure_code` | str | |
| `profit_structure_desc` | str | |
| `psc_codes` | dict | |
| `public_display_flag` | str | |
| `purpose_of_registration` | CodeDescription | `code`, `description` |
| `purpose_of_registration_code` | str | |
| `purpose_of_registration_desc` | str | |
| `registered` | str | |
| `registration_status` | str | |
| `sam_activation_date` | date | |
| `sam_expiration_date` | date | |
| `sam_registration_date` | date | |
| `sba_business_types` | list of SbaBusinessTypes | `code`, `description`, `entry_date`, `exit_date` |
| `special_equip_material` | str | |
| `state_of_incorporation` | CodeDescription | `code`, `description` |
| `state_of_incorporation_code` | str | |
| `state_of_incorporation_desc` | str | |
| `submission_date` | date | |
| `uei` | str | |
| `uei_creation_date` | date | |
| `uei_expiration_date` | date | |
| `uei_status` | str | |
| `uuid` | str | |
| `workforce` | Workforce | `last_verified`, `location_count`, `locations`, `number_of_employees` |

Left out of the shape: `past_performance`, `relationships`.

</details>

<details><summary><b>exclusions</b> &middot; <code>/api/exclusions/</code> &middot; key <code>exclusion_key</code> &middot; 41 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `activate_date` | date | |
| `additional_comments` | str | |
| `cage_code` | str | |
| `classification_type` | str | |
| `create_date` | date | |
| `ct_code` | str | |
| `delisted_at` | str | |
| `display_name` | str | |
| `dnb_open_data` | str | |
| `entity_name` | str | |
| `entity_uei` | str | |
| `evs_investigation_status` | str | |
| `excluding_agency_code` | str | |
| `excluding_agency_name` | str | |
| `exclusion_key` | str | |
| `exclusion_program` | str | |
| `exclusion_type` | str | |
| `first_name` | str | |
| `is_currently_excluded` | bool | |
| `is_fascsa_order` | bool | |
| `last_name` | str | |
| `middle_name` | str | |
| `more_locations` | str | |
| `npi` | str | |
| `organization` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `organization_id` | str | |
| `prefix` | str | |
| `primary_address` | str | |
| `references` | str | |
| `secondary_address` | str | |
| `suffix` | str | |
| `termination_date` | str | |
| `termination_type` | str | |
| `uei` | str | |
| `update_date` | date | |
| `vessel_call_sign` | str | |
| `vessel_flag` | str | |
| `vessel_grt` | str | |
| `vessel_owner` | str | |
| `vessel_tonnage` | str | |
| `vessel_type` | str | |

</details>

<details><summary><b>itdashboard</b> &middot; <code>/api/itdashboard/</code> &middot; key <code>uii</code> &middot; 22 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `agency_code` | int | |
| `agency_name` | str | |
| `bureau_code` | int | |
| `bureau_name` | str | |
| `cio_evaluation` | list of list | |
| `contracts` | list of list | |
| `cost_pools_towers` | list of list | |
| `details` | Details | `business_case_url`, `change_in_status`, `current_uii`, `investment_description`, `it_infrastructure_and_management_type`, `last_updated`, `mission_delivery_and_management_support_area`, `mission_support_investment_categories`, `national_security_system_identifier`, `previous_uii`, `public_urls`, `shared_services_category`, `shared_services_identifier` |
| `funding` | Funding | `fy2020_contribution`, `fy2020_internal_funding`, `fy2021_contribution`, `fy2021_internal_funding`, `fy2022_contribution`, `fy2022_internal_funding`, `fy2023_contribution`, `fy2023_internal_funding`, `fy2024_contribution`, `fy2024_internal_funding`, `fy2025_contribution`, `fy2025_internal_funding` |
| `funding_sources` | list of list | |
| `investment_title` | str | |
| `operational_analysis` | list of list | |
| `organization` | OrganizationOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `organization_id` | str | |
| `part_of_it_portfolio` | str | |
| `performance_actual` | list of list | |
| `performance_metrics` | list of list | |
| `projects` | list of list | |
| `type_of_investment` | str | |
| `uii` | str | |
| `updated_time` | datetime | |
| `url` | str | |

Left out of the shape: `business_case_html`.

</details>

<details><summary><b>gsa_elibrary_contracts</b> &middot; <code>/api/gsa_elibrary_contracts/</code> &middot; key <code>uuid</code> &middot; 10 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `contract_number` | str | |
| `cooperative_purchasing` | bool | |
| `disaster_recovery_purchasing` | bool | |
| `file_urls` | list of list | |
| `idv` | GsaElibraryIdvRef | `award_date`, `key` |
| `recipient` | RecipientProfile | `business_types`, `cage`, `cage_code`, `display_name`, `duns`, `legal_business_name`, `location`, `parent_name`, `parent_uei`, `uei` |
| `schedule` | str | |
| `sins` | list of list | |
| `uei` | str | |
| `uuid` | str | |

</details>

<details><summary><b>vehicles</b> &middot; <code>/api/vehicles/</code> &middot; key <code>uuid</code> &middot; 39 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `agency_details` | dict | |
| `agency_id` | str | |
| `award_date` | date | |
| `awardee_count` | int | |
| `competition_details` | VehicleCompetitionDetails | `commercial_item_acquisition_procedures`, `evaluated_preference`, `extent_competed`, `most_recent_solicitation_date`, `number_of_offers_received`, `original_solicitation_date`, `other_than_full_and_open_competition`, `set_aside`, `simplified_procedures_for_certain_commercial_items`, `small_business_competitiveness_demonstration_program`, `solicitation_identifier`, `solicitation_procedures` |
| `contract_type` | str | |
| `description` | str | |
| `descriptions` | list of str | |
| `fiscal_year` | str | |
| `holder_count` | int | |
| `idv_count` | int | |
| `is_synthetic_solicitation` | bool | |
| `last_date_to_order` | str | |
| `latest_award_date` | date | |
| `metrics` | VehicleMetrics | `avg_offers_received`, `avg_order_value`, `award_concentration_hhi`, `competed_rate`, `days_since_last_order`, `max_order_value`, `obligation_to_ceiling_ratio`, `order_concentration_hhi`, `recent_obligations_24mo`, `recent_orders_24mo`, `top_recipient_share`, `using_agency_count` |
| `naics` | CodeDescription | `code`, `description` |
| `naics_code` | str | |
| `name` | str | |
| `opportunity` | Opportunity | `active`, `agency`, `agency_id`, `archive_date`, `attachments`, `award_amount`, `award_count`, `award_date`, `award_number`, `awarded`, `awardee`, `awardee_uei`, `awards`, `department`, `department_id`, `description`, `first_notice_date`, `last_notice_date`, `latest_notice`, `latest_notice_id`, `link`, `meta`, `naics`, `naics_code`, `notice_history`, `office`, `office_id`, `opportunity_id`, `place_of_performance`, `primary_contact`, `psc`, `psc_code`, `response_deadline`, `sam_url`, `secondary_contact`, `set_aside`, `snippet`, `solicitation_number`, `solicitation_opportunity_id`, `title` |
| `opportunity_id` | str | |
| `order_count` | int | |
| `order_winner_count` | int | |
| `organization` | OrganizationOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `organization_id` | str | |
| `program_acronym` | str | |
| `psc` | CodeDescription | `code`, `description` |
| `psc_code` | str | |
| `set_aside` | str | |
| `solicitation_date` | date | |
| `solicitation_description` | str | |
| `solicitation_identifier` | str | |
| `solicitation_title` | str | |
| `total_obligated` | Decimal | |
| `type_of_idc` | str | |
| `uuid` | str | |
| `vehicle_contracts_value` | Decimal | |
| `vehicle_obligations` | Decimal | |
| `vehicle_type` | str | |
| `who_can_use` | str | |

Left out of the shape: `awardees`.

</details>

<details><summary><b>contracts</b> &middot; <code>/api/contracts/</code> &middot; key <code>key</code> &middot; 63 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `award_date` | date | |
| `award_type` | CodeDescription | `code`, `description` |
| `awarding_office` | Office | `agency`, `agency_code`, `agency_name`, `code`, `department`, `department_code`, `department_name`, `name`, `office_code`, `office_name`, `organization_id` |
| `base_and_exercised_options_value` | Decimal | |
| `commercial_item_acquisition_procedures` | CodeDescription | `code`, `description` |
| `competition` | ContractOrIDVCompetition | `contract_type`, `extent_competed`, `number_of_offers_received`, `other_than_full_and_open_competition`, `solicitation_date`, `solicitation_identifier`, `solicitation_procedures` |
| `consolidated_contract` | CodeDescription | `code`, `description` |
| `contingency_humanitarian_or_peacekeeping_operation` | CodeDescription | `code`, `description` |
| `contract_bundling` | CodeDescription | `code`, `description` |
| `contract_financing` | str | |
| `cost_accounting_standards_clause` | CodeDescription | `code`, `description` |
| `cost_or_pricing_data` | CodeDescription | `code`, `description` |
| `description` | str | |
| `dod_acquisition_program` | str | |
| `dod_transaction_number` | int | |
| `domestic_or_foreign_entity` | CodeDescription | `code`, `description` |
| `epa_designated_product` | CodeDescription | `code`, `description` |
| `evaluated_preference` | CodeDescription | `code`, `description` |
| `fair_opportunity_limited_sources` | CodeDescription | `code`, `description` |
| `fed_biz_opps` | CodeDescription | `code`, `description` |
| `fiscal_year` | int | |
| `foreign_funding` | CodeDescription | `code`, `description` |
| `funding_office` | Office | `agency`, `agency_code`, `agency_name`, `code`, `department`, `department_code`, `department_name`, `name`, `office_code`, `office_name`, `organization_id` |
| `government_furnished_property` | str | |
| `information_technology_commercial_item_category` | CodeDescription | `code`, `description` |
| `inherently_governmental_functions` | CodeDescription | `code`, `description` |
| `key` | str | |
| `legislative_mandates` | LegislativeMandates | `clinger_cohen_act_planning`, `construction_wage_rate_requirements`, `employment_eligibility_verification`, `interagency_contracting_authority`, `labor_standards`, `materials_supplies_articles_equipment`, `other_statutory_authority`, `service_contract_inventory` |
| `local_area_set_aside` | str | |
| `major_program` | str | |
| `naics` | CodeDescription | `code`, `description` |
| `naics_code` | int | |
| `number_of_actions` | int | |
| `number_of_offers_source` | str | |
| `obligated` | Decimal | |
| `obligations_by_fiscal_year` | list of FiscalYearObligation | `fiscal_year`, `obligated` |
| `officers` | Officers | `highly_compensated_officer_1_amount`, `highly_compensated_officer_1_name`, `highly_compensated_officer_2_amount`, `highly_compensated_officer_2_name`, `highly_compensated_officer_3_amount`, `highly_compensated_officer_3_name`, `highly_compensated_officer_4_amount`, `highly_compensated_officer_4_name`, `highly_compensated_officer_5_amount`, `highly_compensated_officer_5_name` |
| `parent_award` | ParentAward | `description`, `idv_type`, `key`, `piid` |
| `performance_based_service_acquisition` | CodeDescription | `code`, `description` |
| `period_of_performance` | PeriodOfPerformance | `current_end_date`, `start_date`, `ultimate_completion_date` |
| `piid` | str | |
| `place_of_manufacture` | CodeDescription | `code`, `description` |
| `place_of_performance` | PlaceOfPerformance | `city_name`, `country_code`, `country_name`, `state_code`, `state_name`, `zip_code` |
| `price_evaluation_percent_difference` | str | |
| `psc` | CodeDescription | `code`, `description` |
| `psc_code` | str | |
| `purchase_card_as_payment_method` | str | |
| `recipient` | RecipientProfile | `business_types`, `cage`, `cage_code`, `display_name`, `duns`, `legal_business_name`, `location`, `parent_name`, `parent_uei`, `uei` |
| `recovered_materials_sustainability` | CodeDescription | `code`, `description` |
| `research` | CodeDescription | `code`, `description` |
| `sam_exception` | CodeDescription | `code`, `description` |
| `set_aside` | CodeDescription | `code`, `description` |
| `simplified_procedures_for_certain_commercial_items` | str | |
| `small_business_competitiveness_demonstration_program` | str | |
| `solicitation_identifier` | str | |
| `subawards_summary` | SubawardsSummary | `count`, `total_amount` |
| `subcontracting_plan` | CodeDescription | `code`, `description` |
| `total_contract_value` | Decimal | |
| `tradeoff_process` | CodeDescription | `code`, `description` |
| `transactions` | list of Transactions2 | `action_type`, `description`, `modification_number`, `obligated`, `transaction_date` |
| `type_of_set_aside_source` | str | |
| `undefinitized_action` | CodeDescription | `code`, `description` |
| `vehicle` | Vehicle | `agency_details`, `agency_id`, `award_date`, `awardee_count`, `awardees`, `competition_details`, `contract_type`, `description`, `descriptions`, `fiscal_year`, `holder_count`, `idv_count`, `is_synthetic_solicitation`, `last_date_to_order`, `latest_award_date`, `metrics`, `naics`, `naics_code`, `name`, `opportunity`, `opportunity_id`, `order_count`, `order_winner_count`, `organization`, `organization_id`, `program_acronym`, `psc`, `psc_code`, `set_aside`, `solicitation_date`, `solicitation_description`, `solicitation_identifier`, `solicitation_title`, `total_obligated`, `type_of_idc`, `uuid`, `vehicle_contracts_value`, `vehicle_obligations`, `vehicle_type`, `who_can_use` |

</details>

<details><summary><b>idvs</b> &middot; <code>/api/idvs/</code> &middot; key <code>key</code> &middot; 76 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `award_date` | date | |
| `awarding_office` | AwardOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `base_and_exercised_options_value` | Decimal | |
| `commercial_item_acquisition_procedures` | str | |
| `competition` | ContractOrIDVCompetition | `contract_type`, `extent_competed`, `number_of_offers_received`, `other_than_full_and_open_competition`, `solicitation_date`, `solicitation_identifier`, `solicitation_procedures` |
| `consolidated_contract` | str | |
| `contingency_humanitarian_or_peacekeeping_operation` | str | |
| `contract_bundling` | str | |
| `contract_financing` | str | |
| `cost_accounting_standards_clause` | str | |
| `cost_or_pricing_data` | str | |
| `description` | str | |
| `dod_acquisition_program` | str | |
| `dod_transaction_number` | str | |
| `domestic_or_foreign_entity` | str | |
| `email_address` | str | |
| `epa_designated_product` | str | |
| `evaluated_preference` | str | |
| `fair_opportunity_limited_sources` | str | |
| `fed_biz_opps` | str | |
| `fee_range_lower_value` | str | |
| `fee_range_upper_value` | str | |
| `fiscal_year` | int | |
| `fixed_fee_value` | Decimal | |
| `foreign_funding` | str | |
| `funding_office` | AwardOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `government_furnished_property` | str | |
| `gsa_elibrary` | GsaElibrary2 | `contract_number`, `cooperative_purchasing`, `disaster_recovery_purchasing`, `external_id`, `extracted_text`, `file_urls`, `schedule`, `sins`, `source_data`, `uei` |
| `idv_contracts_value` | Decimal | |
| `idv_obligations` | Decimal | |
| `idv_type` | CodeDescription | `code`, `description` |
| `idv_website` | str | |
| `inherently_governmental_functions` | str | |
| `key` | str | |
| `legislative_mandates` | LegislativeMandates | `clinger_cohen_act_planning`, `construction_wage_rate_requirements`, `employment_eligibility_verification`, `interagency_contracting_authority`, `labor_standards`, `materials_supplies_articles_equipment`, `other_statutory_authority`, `service_contract_inventory` |
| `local_area_set_aside` | str | |
| `major_program` | str | |
| `multiple_or_single_award_idv` | CodeDescription | `code`, `description` |
| `naics` | CodeDescription | `code`, `description` |
| `naics_code` | int | |
| `number_of_actions` | str | |
| `number_of_offers_source` | str | |
| `obligated` | Decimal | |
| `obligations_by_fiscal_year` | list of FiscalYearObligation | `fiscal_year`, `obligated` |
| `officers` | Officers | `highly_compensated_officer_1_amount`, `highly_compensated_officer_1_name`, `highly_compensated_officer_2_amount`, `highly_compensated_officer_2_name`, `highly_compensated_officer_3_amount`, `highly_compensated_officer_3_name`, `highly_compensated_officer_4_amount`, `highly_compensated_officer_4_name`, `highly_compensated_officer_5_amount`, `highly_compensated_officer_5_name` |
| `order_count` | int | |
| `ordering_procedure` | str | |
| `parent_award` | ParentAward | `description`, `idv_type`, `key`, `piid` |
| `performance_based_service_acquisition` | str | |
| `period_of_performance` | IDVPeriodOfPerformance | `last_date_to_order`, `start_date` |
| `piid` | str | |
| `place_of_performance` | PlaceOfPerformance | `city_name`, `country_code`, `country_name`, `state_code`, `state_name`, `zip_code` |
| `program_acronym` | str | |
| `psc` | CodeDescription | `code`, `description` |
| `psc_code` | str | |
| `recipient` | RecipientProfile | `business_types`, `cage`, `cage_code`, `display_name`, `duns`, `legal_business_name`, `location`, `parent_name`, `parent_uei`, `uei` |
| `recovered_materials_sustainability` | str | |
| `research` | str | |
| `sam_exception` | str | |
| `set_aside` | CodeDescription | `code`, `description` |
| `simplified_procedures_for_certain_commercial_items` | str | |
| `small_business_competitiveness_demonstration_program` | str | |
| `solicitation_identifier` | str | |
| `subawards_summary` | SubawardsSummary | `count`, `total_amount` |
| `subcontracting_plan` | str | |
| `title` | str | |
| `total_contract_value` | Decimal | |
| `total_estimated_order_value` | Decimal | |
| `tradeoff_process` | str | |
| `transactions` | list of Transaction | `action_type`, `description`, `modification_number`, `obligated`, `transaction_date` |
| `type_of_fee_for_use_of_service` | str | |
| `type_of_idc` | CodeDescription | `code`, `description` |
| `undefinitized_action` | str | |
| `uuid` | str | |
| `vehicle_uuid` | str | |
| `who_can_use` | str | |

Left out of the shape: `awards`, `orders`.

</details>

<details><summary><b>otas</b> &middot; <code>/api/otas/</code> &middot; key <code>key</code> &middot; 27 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `award_date` | date | |
| `award_type` | CodeDescription | `code`, `description` |
| `awarding_office` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `base_and_exercised_options_value` | Decimal | |
| `consortia` | str | |
| `consortia_uei` | str | |
| `description` | str | |
| `dod_acquisition_program` | int | |
| `extent_competed` | CodeDescription | `code`, `description` |
| `fiscal_year` | int | |
| `funding_office` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `key` | str | |
| `non_governmental_dollars` | Decimal | |
| `non_traditional_government_contractor_participation` | str | |
| `obligated` | Decimal | |
| `obligations_by_fiscal_year` | list of FiscalYearObligation | `fiscal_year`, `obligated` |
| `parent_award` | ParentAward | `description`, `idv_type`, `key`, `piid` |
| `parent_award_modification_number` | int | |
| `period_of_performance` | PeriodOfPerformance | `current_end_date`, `start_date`, `ultimate_completion_date` |
| `piid` | str | |
| `place_of_performance` | PlaceOfPerformance | `city_name`, `country_code`, `country_name`, `state_code`, `state_name`, `zip_code` |
| `psc` | CodeDescription | `code`, `description` |
| `psc_code` | int | |
| `recipient` | RecipientProfile | `business_types`, `cage`, `cage_code`, `display_name`, `duns`, `legal_business_name`, `location`, `parent_name`, `parent_uei`, `uei` |
| `total_contract_value` | Decimal | |
| `transactions` | list of Transactions | `action_type`, `description`, `modification_number`, `obligated`, `transaction_date` |
| `type_of_ot_agreement` | CodeDescription | `code`, `description` |

</details>

<details><summary><b>otidvs</b> &middot; <code>/api/otidvs/</code> &middot; key <code>key</code> &middot; 25 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `award_date` | date | |
| `awarding_office` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `base_and_exercised_options_value` | Decimal | |
| `consortia` | str | |
| `consortia_uei` | str | |
| `description` | str | |
| `dod_acquisition_program` | str | |
| `extent_competed` | CodeDescription | `code`, `description` |
| `fiscal_year` | int | |
| `funding_office` | AwardingOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `idv_type` | dict | |
| `key` | str | |
| `non_governmental_dollars` | Decimal | |
| `non_traditional_government_contractor_participation` | str | |
| `obligated` | Decimal | |
| `obligations_by_fiscal_year` | list of FiscalYearObligation | `fiscal_year`, `obligated` |
| `period_of_performance` | PeriodOfPerformance | `current_end_date`, `start_date`, `ultimate_completion_date` |
| `piid` | str | |
| `place_of_performance` | PlaceOfPerformance | `city_name`, `country_code`, `country_name`, `state_code`, `state_name`, `zip_code` |
| `psc` | CodeDescription | `code`, `description` |
| `psc_code` | int | |
| `recipient` | RecipientProfile | `business_types`, `cage`, `cage_code`, `display_name`, `duns`, `legal_business_name`, `location`, `parent_name`, `parent_uei`, `uei` |
| `total_contract_value` | Decimal | |
| `transactions` | list of Transactions | `action_type`, `description`, `modification_number`, `obligated`, `transaction_date` |
| `type_of_ot_agreement` | CodeDescription | `code`, `description` |

</details>

<details><summary><b>assistance_direct_payments</b> &middot; <code>/api/assistance/direct_payments/</code> &middot; key <code>key</code> &middot; 55 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `key` | value | |
| `fain` | value | |
| `uri` | value | |
| `former_award_keys` | value | |
| `award_date` | value | |
| `last_action_date` | value | |
| `last_modified_date` | value | |
| `fiscal_year` | value | |
| `assistance_type` | object | |
| `assistance_types_count` | value | |
| `record_type` | value | |
| `listings_count` | value | |
| `transactions_count` | value | |
| `cfda_number` | value | |
| `title` | value | |
| `summary` | value | |
| `purposes_differ` | value | |
| `award_amount_basis` | value | |
| `award_recipient_basis` | value | |
| `business_funds_indicator` | value | |
| `disaster_emergency_fund_codes` | value | |
| `sai_number` | value | |
| `funding_opportunity_number` | value | |
| `funding_opportunity_goals_text` | value | |
| `treasury_accounts_funding_this_award` | value | |
| `federal_accounts_funding_this_award` | value | |
| `object_classes_funding_this_award` | value | |
| `program_activities_funding_this_award` | value | |
| `obligated` | value | |
| `pragmatic_obligations` | value | |
| `non_federal_funding_amount` | value | |
| `indirect_cost_federal_share_amount` | value | |
| `face_value_of_loan` | value | |
| `loan_subsidy_cost` | value | |
| `insurance_coverage_amount` | value | |
| `award_total_obligated` | value | |
| `award_total_outlayed` | value | |
| `award_total_non_federal_funding` | value | |
| `award_total_face_value_of_loan` | value | |
| `award_total_loan_subsidy_cost` | value | |
| `covid19_obligated` | value | |
| `covid19_outlayed` | value | |
| `iija_obligated` | value | |
| `iija_outlayed` | value | |
| `recipient` | object | |
| `recipient_address` | object | |
| `place_of_performance` | object | |
| `awarding_office` | object | |
| `funding_office` | object | |
| `assistance_listing` | object | |
| `period_of_performance` | object | |
| `officers` | object | |
| `obligations_by_fiscal_year` | object | |
| `listings` | object | |
| `transactions` | object | |

</details>

<details><summary><b>assistance_grants</b> &middot; <code>/api/assistance/grants/</code> &middot; key <code>key</code> &middot; 55 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `key` | value | |
| `fain` | value | |
| `uri` | value | |
| `former_award_keys` | value | |
| `award_date` | value | |
| `last_action_date` | value | |
| `last_modified_date` | value | |
| `fiscal_year` | value | |
| `assistance_type` | object | |
| `assistance_types_count` | value | |
| `record_type` | value | |
| `listings_count` | value | |
| `transactions_count` | value | |
| `cfda_number` | value | |
| `title` | value | |
| `summary` | value | |
| `purposes_differ` | value | |
| `award_amount_basis` | value | |
| `award_recipient_basis` | value | |
| `business_funds_indicator` | value | |
| `disaster_emergency_fund_codes` | value | |
| `sai_number` | value | |
| `funding_opportunity_number` | value | |
| `funding_opportunity_goals_text` | value | |
| `treasury_accounts_funding_this_award` | value | |
| `federal_accounts_funding_this_award` | value | |
| `object_classes_funding_this_award` | value | |
| `program_activities_funding_this_award` | value | |
| `obligated` | value | |
| `pragmatic_obligations` | value | |
| `non_federal_funding_amount` | value | |
| `indirect_cost_federal_share_amount` | value | |
| `face_value_of_loan` | value | |
| `loan_subsidy_cost` | value | |
| `insurance_coverage_amount` | value | |
| `award_total_obligated` | value | |
| `award_total_outlayed` | value | |
| `award_total_non_federal_funding` | value | |
| `award_total_face_value_of_loan` | value | |
| `award_total_loan_subsidy_cost` | value | |
| `covid19_obligated` | value | |
| `covid19_outlayed` | value | |
| `iija_obligated` | value | |
| `iija_outlayed` | value | |
| `recipient` | object | |
| `recipient_address` | object | |
| `place_of_performance` | object | |
| `awarding_office` | object | |
| `funding_office` | object | |
| `assistance_listing` | object | |
| `period_of_performance` | object | |
| `officers` | object | |
| `obligations_by_fiscal_year` | object | |
| `listings` | object | |
| `transactions` | object | |

</details>

<details><summary><b>assistance_loans</b> &middot; <code>/api/assistance/loans/</code> &middot; key <code>key</code> &middot; 55 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `key` | value | |
| `fain` | value | |
| `uri` | value | |
| `former_award_keys` | value | |
| `award_date` | value | |
| `last_action_date` | value | |
| `last_modified_date` | value | |
| `fiscal_year` | value | |
| `assistance_type` | object | |
| `assistance_types_count` | value | |
| `record_type` | value | |
| `listings_count` | value | |
| `transactions_count` | value | |
| `cfda_number` | value | |
| `title` | value | |
| `summary` | value | |
| `purposes_differ` | value | |
| `award_amount_basis` | value | |
| `award_recipient_basis` | value | |
| `business_funds_indicator` | value | |
| `disaster_emergency_fund_codes` | value | |
| `sai_number` | value | |
| `funding_opportunity_number` | value | |
| `funding_opportunity_goals_text` | value | |
| `treasury_accounts_funding_this_award` | value | |
| `federal_accounts_funding_this_award` | value | |
| `object_classes_funding_this_award` | value | |
| `program_activities_funding_this_award` | value | |
| `obligated` | value | |
| `pragmatic_obligations` | value | |
| `non_federal_funding_amount` | value | |
| `indirect_cost_federal_share_amount` | value | |
| `face_value_of_loan` | value | |
| `loan_subsidy_cost` | value | |
| `insurance_coverage_amount` | value | |
| `award_total_obligated` | value | |
| `award_total_outlayed` | value | |
| `award_total_non_federal_funding` | value | |
| `award_total_face_value_of_loan` | value | |
| `award_total_loan_subsidy_cost` | value | |
| `covid19_obligated` | value | |
| `covid19_outlayed` | value | |
| `iija_obligated` | value | |
| `iija_outlayed` | value | |
| `recipient` | object | |
| `recipient_address` | object | |
| `place_of_performance` | object | |
| `awarding_office` | object | |
| `funding_office` | object | |
| `assistance_listing` | object | |
| `period_of_performance` | object | |
| `officers` | object | |
| `obligations_by_fiscal_year` | object | |
| `listings` | object | |
| `transactions` | object | |

</details>

<details><summary><b>assistance_other</b> &middot; <code>/api/assistance/other/</code> &middot; key <code>key</code> &middot; 55 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `key` | value | |
| `fain` | value | |
| `uri` | value | |
| `former_award_keys` | value | |
| `award_date` | value | |
| `last_action_date` | value | |
| `last_modified_date` | value | |
| `fiscal_year` | value | |
| `assistance_type` | object | |
| `assistance_types_count` | value | |
| `record_type` | value | |
| `listings_count` | value | |
| `transactions_count` | value | |
| `cfda_number` | value | |
| `title` | value | |
| `summary` | value | |
| `purposes_differ` | value | |
| `award_amount_basis` | value | |
| `award_recipient_basis` | value | |
| `business_funds_indicator` | value | |
| `disaster_emergency_fund_codes` | value | |
| `sai_number` | value | |
| `funding_opportunity_number` | value | |
| `funding_opportunity_goals_text` | value | |
| `treasury_accounts_funding_this_award` | value | |
| `federal_accounts_funding_this_award` | value | |
| `object_classes_funding_this_award` | value | |
| `program_activities_funding_this_award` | value | |
| `obligated` | value | |
| `pragmatic_obligations` | value | |
| `non_federal_funding_amount` | value | |
| `indirect_cost_federal_share_amount` | value | |
| `face_value_of_loan` | value | |
| `loan_subsidy_cost` | value | |
| `insurance_coverage_amount` | value | |
| `award_total_obligated` | value | |
| `award_total_outlayed` | value | |
| `award_total_non_federal_funding` | value | |
| `award_total_face_value_of_loan` | value | |
| `award_total_loan_subsidy_cost` | value | |
| `covid19_obligated` | value | |
| `covid19_outlayed` | value | |
| `iija_obligated` | value | |
| `iija_outlayed` | value | |
| `recipient` | object | |
| `recipient_address` | object | |
| `place_of_performance` | object | |
| `awarding_office` | object | |
| `funding_office` | object | |
| `assistance_listing` | object | |
| `period_of_performance` | object | |
| `officers` | object | |
| `obligations_by_fiscal_year` | object | |
| `listings` | object | |
| `transactions` | object | |

</details>

<details><summary><b>assistance_subgrants</b> &middot; <code>/api/assistance/subgrants/</code> &middot; key <code>key</code> &middot; 17 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `key` | value | |
| `award_key` | value | |
| `fain` | value | |
| `assistance_listings` | value | |
| `prime_assistance_group` | value | |
| `prime_awardee_uei` | value | |
| `prime_recipient_id` | value | |
| `recipient_uei` | value | |
| `recipient_id` | value | |
| `recipient_parent_uei` | value | |
| `recipient_parent_id` | value | |
| `place_of_performance_id` | value | |
| `pop_cd_original` | value | |
| `pop_cd_current` | value | |
| `amount_suspect` | value | |
| `retired_at` | value | |
| `usaspending_permalink` | value | |

</details>

<details><summary><b>subawards</b> &middot; <code>/api/subawards/</code> &middot; key <code>key</code> &middot; 22 fields</summary>

| Field | Type | Nested fields |
| --- | --- | --- |
| `award_key` | str | |
| `awarding_office` | AwardOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `fsrs_details` | FsrsDetails | `id`, `last_modified_date`, `month`, `year` |
| `funding_office` | AwardOffice | `agency_code`, `agency_name`, `department_code`, `department_name`, `office_code`, `office_name`, `organization_id` |
| `highly_compensated_officers` | list of HighlyCompensatedOfficer | `amount`, `name` |
| `key` | str | |
| `piid` | str | |
| `place_of_performance` | SubawardPlaceOfPerformance | `city`, `country_code`, `state`, `zip` |
| `prime_awardee_name` | str | |
| `prime_awardee_uei` | str | |
| `prime_recipient` | RecipientProfile | `business_types`, `cage`, `cage_code`, `display_name`, `duns`, `legal_business_name`, `location`, `parent_name`, `parent_uei`, `uei` |
| `recipient_business_types` | list of str | |
| `recipient_dba_name` | str | |
| `recipient_duns` | str | |
| `recipient_name` | str | |
| `recipient_parent_duns` | str | |
| `recipient_parent_name` | str | |
| `recipient_parent_uei` | str | |
| `recipient_uei` | str | |
| `subaward_details` | SubawardDetails | `action_date`, `amount`, `description`, `fiscal_year`, `number`, `type` |
| `subaward_recipient` | RecipientProfile | `business_types`, `cage`, `cage_code`, `display_name`, `duns`, `legal_business_name`, `location`, `parent_name`, `parent_uei`, `uei` |
| `usaspending_permalink` | str | |

</details>

