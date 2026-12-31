# Import of items from Excel or CSV

**Library > Import** (designers) adds existing parts and assemblies with their properties, such as the parts list of
the system that a team used before. The list has no CAD files, and none are needed. For a list of standard parts of
one class, such as one from the library of a CAD system, see
[Importing standard parts](part-classification.md#importing-standard-parts-c4).

1. Choose the file: `.xlsx`, `.xlsm` or CSV, up to 10,000 rows and 10 MB. The first row that is not empty has the
   column titles, and only the first visible sheet is read.
2. Check what each column is imported as. Columns are matched by their titles; others are not imported.
3. Optionally choose the project of the new items, a class for items without one, and whether to change items that
   are already in Modelryx.
4. **Check the list** shows for each row whether it is new, will change an item, changes nothing, or has a problem.
5. **Import** saves all rows without a problem, together or not at all.

## Columns

| Import as | Notes |
| --- | --- |
| Item number | Finds an existing item, in upper or lower case. An empty one gets the next number of the selected template |
| Name | Required for a new item |
| Description, Category | |
| Type | Part or Assembly. Part when empty. The type of an existing item cannot be changed |
| Class | The code, the name, or the path (`Fastener / Screw`). A name that several classes have needs the code or path |
| Properties of classes | A property is saved if the class of the item has it. Otherwise the row is imported without it and says so |

Properties are those of [classes](part-classification.md). To import another one, such as a supplier, an administrator
adds it to a class first. Numbers are read as in the import of standard parts: "20,5" and "20 mm" are fine, and
another unit is an error.

## Rules

| Topic | Rule |
| --- | --- |
| Items without a CAD file | Everybody who can access the item finds it in the Library, in searches and on its page. **Add CAD file** on its page uploads the first revision; from then on the normal rules for revisions apply |
| Changing existing items | Only when chosen. Empty cells change nothing, so a value cannot be removed this way. The check shows the old and new values |
| Another class | Values that the new class also has are kept. The check lists the ones that are removed |
| Standard parts | Only reviewers and administrators change the class and properties of a part with a standard status |
| Access | New items are General, or restricted to the chosen project. Existing items keep their projects. The number of an item that the person cannot read is an error and does not say more |
| The same file again | Changes nothing, so a list with problems can be corrected and imported again |
| Audit log | `item.created`, `item.updated` or `classification.item.updated` for each item, and `item_list.import` with the numbers of the whole import |

**A file from Export in the Library can be changed and imported.** Its columns for the revision, state, CAD system,
statuses and date are not imported. Material and mass in it come from the CAD file; they are saved only when a class
has properties with these names.

## API

| Method and path | Purpose |
| --- | --- |
| `POST /api/v1/items/import/read?filename` | The file as request body; returns its columns, rows, suggested columns and the properties to choose from. Stores nothing |
| `POST /api/v1/items/import` | `{columns, rows, lines, class_id?, project_id?, update_existing?, create?}`; a result for each row. Only `create: true` writes |

Both need the designer role. `services/table_import.py` reads the files, and `services/item_import.py` checks and saves
the rows. Migration `0022` adds `parts.imported`, which makes an item without a revision readable.

A BOM cannot be imported: the structure of an assembly comes from its CAD file.
