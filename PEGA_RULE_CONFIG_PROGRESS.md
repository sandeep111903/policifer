# Pega Rule Configuration Progress Checkpoint (`Financial_1` — Branch `BP-25`)

> **Updated At**: 2026-11-12 (All 5 Steps Complete & Verified)
> **Purpose**: Records the completed Pega rule configuration for the **Field Management** (`OZQGVU-Financial_1-Work-FieldManagement`) -> **Publish Catalog Version** integration with Policifer (`POST https://sandeep-111903--fin-api-fastapi-app.modal.run/v1/schema/canonical-fields`).

---

## 1. Environment & Ruleset Context

| Setting | Value |
| :--- | :--- |
| **Pega Infinity Server** | `https://cognizant24.pegalabs.io/prweb` |
| **Application** | `Financial_1` (`01.01.01`) |
| **Active Development Branch** | `BP-25` |
| **Target Branch Ruleset** | `Financial_1_Branch_BP-25:01-01-01` |
| **Custom DX Component Library** | `Pega_Extensions/1.0.0` in `DocumentIntelligenceComponents:01-01-01` (Published & Live) |
| **Field Management Case Class** | `OZQGVU-Financial_1-Work-FieldManagement` |
| **Integration Class (Option A)** | `CTS-Int-FinDoc-CanonicalField` (inherits from `CTS-Int-FinDoc` -> `CTS-Int`) |
| **Policifer Live Modal Endpoint** | `POST https://sandeep-111903--fin-api-fastapi-app.modal.run/v1/schema/canonical-fields` |

---

## 2. Completed & Verified Rules (`Financial_1_Branch_BP-25:01-01-01`)

### A. Policifer Backend & DX Component (100% Complete & Deployed)
1. **`Pega_Extensions_CanonicalSchemaManager`** (`dxcb-components/src/components/Pega_Extensions_CanonicalSchemaManager/index.tsx`):
   - Published bundle `PE0100_Pega_Extensions_CanonicalSchemaManager.9e28c533.js` to `DocumentIntelligenceComponents:01-01-01`.
   - Dispatches `createWork('OZQGVU-Financial_1-Work-FieldManagement', { flowType: 'pyStartCase', openCaseViewAfterCreate: false, startingFields: { ... } })` and defers catalog updates until case approval.
2. **Policifer API Upsert & CSV Synonym Parser** (`src/fin/api/schemas.py`, `src/fin/mapping/registry.py`, `src/fin/api/app.py`):
   - Deployed live to `https://sandeep-111903--fin-api-fastapi-app.modal.run`.

### B. Pega Integration Rules on `CTS-Int-FinDoc-CanonicalField` (100% Complete & Verified via MCP)
1. **Integration Class (`Rule-Obj-Class`)**:
   - `CTS-Int-FinDoc-CanonicalField` (`RULE-OBJ-CLASS CTS-INT-FINDOC-CANONICALFIELD`)
2. **13 Integration Properties (`Rule-Obj-Property`) on `CTS-Int-FinDoc-CanonicalField`**:
   - `request_body_POST` (`Page` of `CTS-Int-FinDoc-CanonicalField`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD REQUEST_BODY_POST #20261111T215221.872 GMT`
   - `response_body_POST` (`Page` of `CTS-Int-FinDoc-CanonicalField`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD RESPONSE_BODY_POST #20261111T215222.886 GMT`
   - `tenant_id` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD TENANT_ID #20261111T215223.813 GMT`
   - `field_id` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD FIELD_ID #20261111T215224.723 GMT`
   - `label` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD LABEL #20261111T215225.631 GMT`
   - `field_type` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD FIELD_TYPE #20261111T215226.488 GMT`
   - `document_category` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD DOCUMENT_CATEGORY #20261111T215227.361 GMT`
   - `definition` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD DEFINITION #20261111T215228.239 GMT`
   - `formula` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD FORMULA #20261111T215229.234 GMT`
   - `synonyms_nl` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD SYNONYMS_NL #20261111T215230.172 GMT`
   - `synonyms_en` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD SYNONYMS_EN #20261111T215231.130 GMT`
   - `is_active` (`String/TrueFalse`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD IS_ACTIVE #20261111T215232.084 GMT`
   - `PublishStatus` (`String/Text`) — `RULE-OBJ-PROPERTY CTS-INT-FINDOC-CANONICALFIELD PUBLISHSTATUS #20261111T215233.095 GMT`
3. **REST Connector (`Rule-Connect-REST`)**:
   - `PublishCanonicalField` (`RULE-CONNECT-REST CTS-INT-FINDOC-CANONICALFIELD PUBLISHCANONICALFIELD #20261111T215336.328 GMT`)
   - Endpoint: `https://sandeep-111903--fin-api-fastapi-app.modal.run/v1/schema/canonical-fields` (`POST`, JSON request `.request_body_POST`, JSON response `.response_body_POST`).
4. **Request & Response Data Transforms (`Rule-Obj-Model`)**:
   - `DT_MapFieldPublishRequest` (`RULE-OBJ-MODEL CTS-INT-FINDOC-CANONICALFIELD DT_MAPFIELDPUBLISHREQUEST #20261111T215337.059 GMT`)
   - `DT_MapFieldPublishResponse` (`RULE-OBJ-MODEL CTS-INT-FINDOC-CANONICALFIELD DT_MAPFIELDPUBLISHRESPONSE #20261112T055555.242 GMT`)
5. **Data Page (`Rule-Declare-Pages`)**:
   - `D_PublishCanonicalField` (`RULE-DECLARE-PAGES D_PUBLISHCANONICALFIELD #20261112T055603.791 GMT`)

### C. Case-Level Publication Wiring on `OZQGVU-Financial_1-Work-FieldManagement` (100% Complete & Verified via MCP)
1. **Wrapper Data Transform (`Rule-Obj-Model`)**:
   - `DT_PublishCatalogVersion` (`RULE-OBJ-MODEL OZQGVU-FINANCIAL_1-WORK-FIELDMANAGEMENT DT_PUBLISHCATALOGVERSION #20261112T060605.277 GMT`)
   - Initializes `DataSource` (`CTS-Int-FinDoc-CanonicalField`), invokes `D_PublishCanonicalField[FieldID: .FieldID, FieldLabel: .FieldLabel, FieldType: .FieldType, DocumentCategory: .DocumentCategory, Definition: .Definition, Formula: .Formula, SynonymsNL: .SynonymsNL, SynonymsEN: .SynonymsEN, TenantID: "default"].PublishStatus` -> `.PublicationOutcome`, and sets `.FieldStatus = "Active"`.
2. **Catalog Publication Flow (`Rule-Obj-Flow`)**:
   - `PublishedResolution_Flow` (`RULE-OBJ-FLOW OZQGVU-FINANCIAL_1-WORK-FIELDMANAGEMENT PUBLISHEDRESOLUTION_FLOW #20261110T102634.162 GMT`)
   - Shape `Utility1` (`Publish Catalog Version`) wired to `pzRunDataTransform` -> `DT_PublishCatalogVersion`.
