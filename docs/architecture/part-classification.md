# Part classification

Part classification gives every item an optional **class** from a managed class tree, typed
**attribute values** for that class, and an optional **standard status** that puts the item in
the standard component library. It is phase C1 of the classification plan; the library page,
search filters, AI suggestions and reuse hints build on it.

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
| `PUT /api/v1/items/{id}/classification` | Designer; status needs reviewer or admin | `{class_id, attribute_values, standard_status?}`; values replace the old ones, an omitted status is kept |
| `DELETE /api/v1/items/{id}/classification` | Designer (reviewer or admin for standard parts) | Remove the classification |

`GET /api/v1/items` accepts `class_id` (the class and all subclasses) and repeated
`standard_statuses` (`PREFERRED`, `APPROVED`, `RESTRICTED`, `OBSOLETE`, or `NONE` for items
without a status). Item responses carry `class_id`, `class_name` and `standard_status`.

## Storage

Migration `0012` adds `part_classes`, `part_class_attributes` and `item_classifications`
(one row per classified item, values in JSONB). Purging an item deletes its classification.
