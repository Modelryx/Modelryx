# Part classification

Part classification gives every item an optional **class** from a managed class tree, typed
**attribute values** for that class, and an optional **standard status** that puts the item in
the standard component library. Phase C1 added classes and item
classification; phase C2 added the Standard parts page, attribute search, the search class
filter and Ask Modelryx's `find_standard_parts` tool. AI suggestions and reuse hints come next.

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

## Storage

Migration `0012` adds `part_classes`, `part_class_attributes` and `item_classifications`
(one row per classified item, values in JSONB). Purging an item deletes its classification.
