# Part classification

Part classification gives every item an optional **class** from a managed class tree, typed
**attribute values** for that class, and an optional **standard status** that puts the item in
the standard component library. Phase C1 added classes and item
classification; phase C2 added the Standard parts page, attribute search, the search class
filter and Ask Modelryx's `find_standard_parts` tool. Phase C3 added suggestions, and C4 the
import of parts lists and reuse hints.

## Concepts

| Concept | Meaning |
| --- | --- |
| Class | A node in the tree, for example `FASTENER` › `FASTENER.SCREW` › `FASTENER.SCREW.SHCS`. Codes are unique and stored in upper case. |
| Attribute | A typed field of a class: `TEXT`, `NUMBER`, `INTEGER`, `BOOLEAN` or `ENUM` (a list of allowed values). Number attributes may have a unit. |
| Inheritance | A class has every attribute of its ancestors, then its own. A key can appear only once along a root-to-leaf path. |
| Classification | One class per item, with attribute values checked against the class's attributes. |
| Standard status | `PREFERRED` (first choice), `APPROVED` (allowed), `RESTRICTED` (only with a reviewer's agreement) or `OBSOLETE` (not for new designs). Empty for ordinary parts. |

## Rules

- Only administrators change the tree and attributes (Admin › Classification).
- A class's parent is fixed when it is created. A class with subclasses or items can't be
  deleted; retire it instead. A retired class, or a class below a retired one, takes no new
  items; items already in it keep it and can still be edited.
- An attribute that any item has a value for can't be removed or change type, and a list
  attribute can't drop a value that items use. Labels, units, required flags and new list
  values can change at any time.
- Designers (`item.author`) classify items and fill in values. Values are normalized: text is
  trimmed, numbers parsed, list values matched without regard to case.
- Reviewers or administrators (`revision.review` or `system.administer`) set the standard
  status. Once an item has a standard status, only they change its class or values, or remove
  its classification.
- `PREFERRED` and `APPROVED` items need every required attribute. Other items may be partly
  filled; the API reports `missing_required`.
- Every change is written to the audit log as `classification.*`.

The free-text item `category` is unchanged and independent of the class.

## API

| Method and path | Who | Purpose |
| --- | --- | --- |
| `GET /api/v1/classification/classes` | Everyone | The tree, depth first, with own and inherited attributes and item counts |
| `GET /api/v1/classification/classes/{id}` | Everyone | One class |
| `POST /api/v1/classification/classes` | Admin | `{code, name, description?, parent_id?, sort_order?}` |
| `PATCH /api/v1/classification/classes/{id}` | Admin | `{name?, description?, is_active?, sort_order?}` |
| `DELETE /api/v1/classification/classes/{id}` | Admin | Delete an unused leaf class |
| `POST /api/v1/classification/classes/{id}/attributes` | Admin | `{key, label, data_type, unit?, allowed_values?, required?, sort_order?}` |
| `PATCH /api/v1/classification/attributes/{id}` | Admin | `{label?, data_type?, unit?, allowed_values?, required?, sort_order?}` |
| `DELETE /api/v1/classification/attributes/{id}` | Admin | Remove an unused attribute |
| `GET /api/v1/items/{id}/classification` | Item readers | Class path, effective attributes, values, `missing_required`, status, `can_edit`, `can_set_status` |
| `PUT /api/v1/items/{id}/classification` | Designer; status needs reviewer or admin | `{class_id, attribute_values, standard_status?, accepted_suggestion?}`; values replace the old ones, an omitted status is kept |
| `DELETE /api/v1/items/{id}/classification` | Designer (reviewer or admin for standard parts) | Remove the classification |

`GET /api/v1/items` accepts `class_id` (the class and all subclasses) and repeated
`standard_statuses` (`PREFERRED`, `APPROVED`, `RESTRICTED`, `OBSOLETE`, or `NONE` for items
without a status). Item responses carry `class_id`, `class_name` and `standard_status`.

## Standard parts library (C2)

**Standard parts** in the navigation lists classified parts. Pick a class in the tree (its
subclasses are included) and filter by its attributes: a value for list and yes/no attributes
(with counts of each value), a from/to range for numbers (with the class's lowest and highest
value as hints), and "contains" for text. Status checkboxes narrow to Preferred, Approved,
Restricted or Obsolete; by default only parts with a status are shown, and **Include parts
without a status** shows every classified part. Results are ordered Preferred, Approved, no
status, Restricted, Obsolete, then by part number, and only include parts the user can read.

`POST /api/v1/classification/library/search` serves the page:

```json
{
  "class_id": "…",
  "filters": [
    {"key": "thread", "equals": "M6"},
    {"key": "length", "min": 16, "max": 30},
    {"key": "material", "contains": "stainless"}
  ],
  "standard_statuses": ["PREFERRED", "APPROVED"],
  "standard_only": true,
  "text": "socket",
  "limit": 25,
  "offset": 0
}
```

A filter names an attribute by key or label and uses `equals`, `one_of` (list attributes),
`min`/`max` (numbers, in the attribute's unit) or `contains` (text). Attribute filters need a
class. The response has `items` (part, current revision, class path, status, values), `total`,
the class's `attributes`, `facets` (value counts and number ranges, computed before attribute
filters) and `applied` (the filters in words). A bad filter returns 422 with the reason.

**Engineering search.** The existing `filters.classification` ("classified as screw") now
matches the free-text category or a part class by code or name, singular or plural, including
subclasses.

**Ask Modelryx.** The `find_standard_parts` tool runs the same search for questions such as
"Is there a standard M6 socket screw up to 25 mm long?". It takes a class code or name, attribute
filters and statuses; when the class is unknown or ambiguous it returns the classes to choose
from. The tool is used when an AI provider is configured; it has no provider-free intent yet.

## Classification suggestions (C3)

Modelryx proposes a class and attribute values; nothing is stored until a designer accepts.

**Rules (always on, no AI provider needed).** Each active class is scored from the item's
part number, name, description, category and current revision description:

- the class name as a phrase ("socket head cap screw"), plurals folded; or some of its words;
- the class code; the category equal to the class name; a matching parent class name;
- the classes of similarly named items you can read (shared words, Jaccard 0.5 or more).

Classes scoring under 0.3 are dropped. Confidence is **high** for a score of 0.75 or more that
leads the next class by 0.2, **medium** for 0.5 and a 0.1 lead, else **low**. Values come from
the CAD metadata (material into a material attribute, matching a list value; mass into a mass
attribute in kg, g or lb), list values named in the text ("M6"), metric sizes ("M6x20" gives a
thread size and a length; "M8x1.25x30" skips the pitch) and labelled numbers ("thickness 3",
"bore 20"). Each value carries its source and goes through the same validation as manual input.

**AI model (when a chat provider is configured).** On the item page the model may refine the
rule result: it is shown the rule candidates first and, for a tree of up to 60 active classes,
every other active class, and picks the most specific one or none. It knows standard numbers
and synonyms the rules do not ("ISO 4762 M6x20", "6205-2RS", "hex bolt"). An answer naming a
class it was not shown is ignored. Values the rules read from the CAD metadata and the text are
kept; the model fills the rest. On any provider or parsing failure the rule suggestion is shown
with `model_status: "unavailable"`. `MODELRYX_AI_CLASSIFICATION_SUGGESTIONS_ENABLED=false` keeps
suggestions rule-based. The review queue never calls the model, so one page costs no tokens.

| Method and path | Who | Purpose |
| --- | --- | --- |
| `POST /api/v1/items/{id}/classification/suggest` | Designer who can read the item | `{use_model?}`; class, path, confidence, values with sources, candidates with reasons, `method` (`rules` or `model`), `model_status` |
| `GET /api/v1/classification/suggestions` | Designer | `?limit&offset&text`; unclassified active items you can read, newest first, each with a rule suggestion |

**In the web app.** The item's Classification section has **Suggest class** (and **Suggest**
while editing), which fills the form and shows where each value came from; saving accepts it.
**Standard parts > Classify items** lists unclassified items with their suggestions: **Accept**
one, **Accept N high-confidence suggestion(s)**, or **Open** an item to change it first.
Accepting records `accepted_suggestion` (`rules` or `model`) in the `classification.item.updated`
audit entry.

**Evaluation.** `python -m modelryx.classification_eval` (from `server/`) scores the
suggestions on `tests/ai_eval/classification_eval_v1.json`: 35 items over a 16-class starter
tree, five of them "hard" (standard numbers and synonyms). `--model` adds the configured chat
model, `--set` takes your own set in the same format, `--output` writes the full report. The
report gives class accuracy (plain and hard), top-3 recall, precision of high-confidence
suggestions, no-class accuracy and value precision and recall. Rules only: every plain case and
no-class case right, 0 of 5 hard cases (one lands on the parent class), value precision 1.0.
The set was written alongside the rules, so treat the plain score as a regression check, not a
measure of real-world accuracy; an organization's own items are the real test.

## Importing standard parts (C4)

**Standard parts > Import parts** (designers) fills the library from an Excel or CSV list, for example one
exported from the library of a CAD system. The list has no CAD files, and none are needed.

1. Choose the class of the parts, and optionally the CAD system that the list comes from.
2. Choose the file: `.xlsx`, `.xlsm` or CSV, up to 2,000 rows and 10 MB. The first row that is not empty has the
   column titles, and only the first visible sheet is read. Columns are matched by title with the attributes of the
   class and with item number, name, description and name in the CAD system. Correct them if needed.
3. **Check the list** shows for each row whether it is new, already in the library, or has a problem.
4. **Import** adds the new parts. Rows with a problem are left out.

| Topic | Rule |
| --- | --- |
| Status | Imported parts have none. Reviewers and administrators select parts on the Standard parts page, with **Include parts without a status**, and set the status of all of them |
| Same part | Same class, and the same value for every required attribute, with no other value that differs. Without all required values, all values must be the same. Text is compared without case |
| Already in the library | Creates nothing. Its name in the CAD system is added, so one item can have a name for each CAD system |
| Item number | From the file, or from the selected numbering template when empty |
| Numbers | "20,5" and "20 mm" are read. Another unit is an error and is not converted, and so is "1,000", which can mean two numbers |
| Access | New parts are General: everybody can read them, also before they have a CAD file |

A part without a CAD file is listed on the Standard parts page, but not in the Library. **Add CAD file** on its page
uploads the first revision. Until then its classification can be changed but not removed.

| Method and path | Who | Purpose |
| --- | --- | --- |
| `POST /api/v1/classification/import/read?class_id&filename` | Designer | The file as request body; returns its columns, rows and suggested columns. Stores nothing |
| `POST /api/v1/classification/import` | Designer | `{class_id, columns, rows, lines, cad_system?, create?}`; a result for each row. Only `create: true` writes |

Vendor libraries can have license terms for their content. Import only lists that your organization may use;
Modelryx has no vendor content of its own.

## Reuse hints (C4)

The **Insights** card of a part, and "Anything unusual about this part?" in Ask Modelryx, say when a preferred or
approved part may do the same job (`services/standard_reuse.py`). No AI provider is needed. The first of these that
finds something is used:

1. **Name in a CAD system.** The item number, name or CAD file name is one that a library part has in a CAD system.
   Case, punctuation and file endings do not matter: `ISO 4762 - M6 x 20.ipt` is `iso_4762 m6x20`.
2. **Same sizes.** The class is the part's own, or a suggestion with high or medium confidence. Numbers and list
   values must be the same; those that are required must be known. A different or unknown material is stated, since it
   can be intended. Mass is not compared.

A hint changes nothing. Parts that are preferred or approved themselves get none.

## Restricted and obsolete parts in use (C4)

Restricted parts are for use only with a reviewer's agreement, and obsolete parts are not for new designs. Modelryx
warns where they are used (`services/standard_usage.py`). It never blocks or replaces anything, and no AI provider is
needed.

| Where | What it says |
| --- | --- |
| **Release revision** dialog and the change order page | The restricted or obsolete parts at any level of the BOM that is released, obsolete first, each with a preferred or approved part of the same sizes when one is known. Parts in projects the reader cannot open are only counted. Released components are listed too: being released does not make a part a good choice |
| **Insights** of a restricted or obsolete part (and "Anything unusual about this part?") | "This is an obsolete standard part. Do not use it in new designs." or "Use it only with a reviewer's agreement.", and the replacement when one is known |
| **Insights** of an assembly | "N components are restricted or obsolete standard parts", with the parts and replacements (up to 10 named). Up to 2,000 components at any level are looked at; the check is `partial` beyond that |
| Release history | The `revision.released` audit entry records `restricted_or_obsolete_components` |

The replacement is found as for reuse hints: same class or a subclass, the same sizes, Preferred before Approved.
`action-availability` and the change order response carry the list in `release_warning.standard_parts`
(with `standard_parts_hidden_count`); `release_warning` is now also sent when nothing is in work but such parts are used.

## ISO/DIN starter class tree (C5)

**Administration > Classification > Add ISO/DIN starter classes** adds 28 classes for common standard parts, with
their attributes (`services/classification_starter.py`):

- **Fasteners** (material, surface): **Screws** (thread M2 to M24, length, property class) with socket head cap
  screw ISO 4762 / DIN 912, hex head screw ISO 4017 / DIN 933, hex head bolt ISO 4014 / DIN 931, countersunk socket
  screw ISO 10642 / DIN 7991, button head socket screw ISO 7380 and set screw ISO 4026 / DIN 913; **Nuts** (thread,
  property class) with ISO 4032 / DIN 934, lock nut ISO 7040 / DIN 982 and thin nut ISO 4035 / DIN 439; **Washers**
  (nominal size, inner and outer diameter, thickness) with ISO 7089 / DIN 125 and ISO 7093 / DIN 9021; **Pins**
  (diameter, length) with dowel pin ISO 8734 / DIN 6325 and spring pin ISO 8752 / DIN 1481; **Retaining rings** with
  DIN 471 and DIN 472.
- **Bearings** (bore, outer diameter, width, seal, designation): deep groove ball and cylindrical roller bearings
  (ISO 15).
- **Shaft keys** (width, height, length): parallel key DIN 6885 / ISO 773.
- **Seals** (material): O-ring ISO 3601 (inner diameter, cross-section).

Loading adds only what is missing. A class whose code already exists is kept as it is, with its own attributes and
none of the starter ones, and the missing starter subclasses are added under it. Loading again changes nothing. Every
class can then be renamed, extended or retired like any other. The tree has classes only, no parts.

`POST /api/v1/classification/starter-tree` (administrators) returns `created_classes`, `kept_classes`,
`created_attributes` and `skipped_attributes` (keys already used on the class's path), and records
`classification.starter_tree.loaded` in the audit log.

Suggestions read the names in brackets: a class named "Socket head cap screw (ISO 4762 / DIN 912)" matches an item
called "ISO 4762 M6x20" or "DIN 912 M6x20" as well as "socket head cap screw".

## Storage

Migration `0012` adds `part_classes`, `part_class_attributes` and `item_classifications`
(one row per classified item, values in JSONB). Purging an item deletes its classification.
Migration `0017` adds `item_classifications.library_entry` for imported parts and `item_cad_names`
for their names in CAD systems.
