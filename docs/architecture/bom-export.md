# BOM and list export

**Status:** done. A BOM can be exported on the Structure page and with Ask Modelryx, and the list of the Library on
the Library page.

Purchasing, production and suppliers work with spreadsheets. Today a BOM can only be read on the screen, so people
copy it by hand. This document proposes an **Export** button for a BOM and for the Library, with Excel and CSV files.

## What exists

| Already there | Missing |
| --- | --- |
| The server puts a BOM together over up to 20 levels, for the current content, an older version or a release (`api/assemblies.py`) | A file to download |
| It can also make a **parts list**: every part once, with its total quantity, and without suppressed and reference parts (`view=parts_only`). It knows phantom, purchased and inseparable assemblies | No page uses this view |
| Material and mass of each revision, and the class and standard status of each item (`services/part_data.py`) | They are not on the Structure page |
| The Library filters and sorts on the server, in pages of up to 100 | A way to get all pages at once |

## Decisions

| Question | Proposal | Not proposed |
| --- | --- | --- |
| 1. Which BOMs can be exported? | Three: **Parts list** (each part once, total quantity; chosen at first), **Structure** (all levels), and **Direct components** (first level only) | Only what the page shows. It has one level open at first, which nobody can order from |
| 2. Which formats? | **Excel** (`.xlsx`, chosen at first) and **CSV** | CSV only. Excel changes data when it opens a CSV file: item number `00123` becomes `123`, and `1E5` becomes `100000` |
| 3. Which columns? | A fixed set, the same for everybody, see [below](#columns) | Everybody chooses columns. It is more work, and files from two people cannot be compared. It can be added later |
| 4. What if somebody may not read one of the parts? | No file, with a message, as on the Structure page | A file without these parts. A BOM with missing lines looks complete, and parts would not be ordered |
| 5. How much of the Library? | Everything that matches the search and filters, up to 10,000 items. Beyond that, a message asks to filter more | Only the page that is open |

## What the user sees

**On the Structure page of an assembly**, an **Export** button opens a small dialog:

- **Contents:** Parts list, Structure or Direct components.
- **Format:** Excel or CSV.
- An assembly without components has no button.
- Below, one line says which BOM it is: "Released BOM of revision B" or "Working BOM of revision C, can still change".

The file is named after its contents: `ASM-1001_B_parts-list.xlsx`.

**On the Library page**, **Export** saves the list with the current search, filters and order, and says how many items
it will contain: "Export 214 items". `Library_2027-01-15.xlsx` is an example of its name.

Everybody who can see a BOM or a list can export it. No new permission is needed.

## Columns

### Parts list

| Column | Example | Notes |
| --- | --- | --- |
| Item number | `BRK-200` | As text, so zeros at the start stay |
| Name | Bearing bracket | |
| Revision | B | Two revisions of an item are two lines |
| State | Released | Shows what must not be ordered yet |
| Total quantity | 8 | Over all levels, times the quantity of each assembly above |
| Type | Part | Part or assembly. A purchased assembly is one line |
| BOM structure | Purchased | From the CAD file: normal, purchased or inseparable |
| Material | Steel S235 | |
| Mass per piece (kg) | 0.35 | Empty if unknown, never 0 |
| Total mass (kg) | 2.8 | Mass per piece times total quantity |
| Class | Bracket | |
| Standard status | Preferred | For standard parts |
| Description | | |

### Structure and Direct components

The same columns, with these changes:

- **Level** (1, 2, 3 …) and **Position** (`1`, `1.1`, `1.2`) come first.
- **Quantity** is the one in the assembly directly above. **Total quantity** follows it.
- The same part in several places has several lines. Lines of one assembly with the same item revision are put
  together, and their quantities are added.

In Excel the levels are also grouped, so that subassemblies can be folded.

### Library

Item number, name, type, current revision, state, CAD system, item status, class, standard status, material, mass (kg),
description, and the date and time of the last change (UTC).

### In every Excel file

A second sheet **About this file** answers what is asked later about a printed or forwarded list:

- the assembly, its revision and version, and whether it was released or still in work;
- for a list: the search, the filters and the order;
- who exported it and when;
- what was left out, such as "3 suppressed, 1 reference";
- the number of lines, and for how many parts the mass is unknown.

A CSV file only has the table, because other programs read it.

## Rules

- **An assembly whose components are not known stays in the list as one line.** Until now, `parts_only` left it out
  without a word.
- **The numbers are those of Modelryx.** The parts list uses the same server code that the API uses for `parts_only`.
  All three contents leave out suppressed, excluded and reference parts, so that their total quantities agree.
- **A release stays a release.** For a released revision, the file has the BOM that was frozen with the release. For an
  older version of an assembly, only direct components are known exactly, as on the Structure page, so only these are
  offered.
- **No formulas from data.** A name that starts with `=`, `+`, `-` or `@` could run as a formula on the computer of the
  person who opens the file. Excel files store it as text. In CSV files it gets an apostrophe in front. Negative
  numbers in number columns stay numbers.
- **CSV that opens correctly:** UTF-8 with a byte order mark, comma as the separator, point as the decimal sign, and
  lines that end with CRLF. On a PC with a decimal comma, Excel puts everything into one column when the file is
  double-clicked; for these, the Excel format is the better choice, and the dialog says so.
- **Each export is in the audit log**, as `bom.export` or `item_list.export`, with the contents, the format and the
  number of lines, but not the lines themselves. Data that leaves the system can then be traced.
- **Limits:** 50,000 lines for a BOM and 10,000 items for a list. Above that there is a message instead of half a file.

## How it is built

**Server.** A new module `services/table_export.py` writes a table as Excel or CSV and knows nothing about BOMs.
`api/bom_export.py` turns a BOM into its lines, and `api/item_list_export.py` the results of a search. The table writer can be used later by other exports.

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/items/{item}/revisions/{revision}/bom/export` | `contents` = `parts`, `structure` or `direct`; `format` = `xlsx` or `csv`; `snapshot_id` for an older version |
| `POST /api/v1/search/export` | The search request of the Library, and `format` |

Errors are the same as for reading the BOM or the search: `404` for what the caller may not see, `403` if a component is not
readable, and `409` if the item is not an assembly. A result above the limits is a `422`.

**New dependency:** `XlsxWriter` (BSD 2-Clause). It only writes files, needs no other packages, and can write large tables
without keeping them in memory. `openpyxl` was considered too; it also reads files, which is not needed here. The
[license list](../operations/third-party-licensing.md) gets an entry.

**Page.** The two buttons and the dialog. The download goes through the normal sign-in, so there are no public
links to files.

No migration is needed, and no CAD worker changes.

## Checks before it counts as done

- A BOM with phantom, purchased, inseparable, reference and suppressed parts, where total quantities are calculated by
  hand, and are equal in all three contents.
- A subassembly used several times, and an item in two revisions.
- Item numbers `00123`, `1E5` and `=1+1`, umlauts and Chinese characters, opened in Excel.
- A released BOM after its parts got new revisions.
- A user without access to one part.
- 50,000 lines in about 2 seconds, with about 300 MB of memory at most. **Measured** with 495 subassemblies of 100 lines.
  It took 10 seconds until each subassembly was read only once, which also helps all other requests for a BOM.
- A list of 10,000 items. **Measured** with 8 KB of metadata for each: 5 seconds and 100 MB of memory. With a text search
  that finds all of them it takes 40 seconds, which is the time of the search itself, also on the page.

## Order of work

1. **BOM export on the server**, with tests: table writer, parts list, structure, direct components, audit log.
   **Done.**
2. **Export on the Structure page.** **Done.**
3. **Library export**, on the server and on the page. **Done.**
4. **Ask Modelryx**: "export the parts list" shows the button for it. The file is still made by the user's click.
   **Done.** See [Exporting a BOM](../ai/assistant.md#exporting-a-bom).

Steps 1 and 2 already let purchasing work with the data.

## Not included

- Own columns, own templates and company logos.
- The attributes of a class as columns. They are useful on the Standard parts page and can follow there.
- Prices and suppliers. Modelryx does not have them.
- PDF, and sending files by email.
- Importing a changed file. The CAD file stays the source of the BOM.
- An export to an ERP system. It can use the same lines later.
