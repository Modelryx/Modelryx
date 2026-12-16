# 2. Find items

[User guide](README.md) · Previous: [Getting started](01-getting-started.md) · Next: [Create a new item](03-new-item.md)

An **item** is a managed part or assembly with a stable item number, such as `PART-000002`.
Each item has one or more **revisions** (A, B, …). Each revision holds versions of its CAD files
and the previews, properties and BOM that Modelryx extracts from them.

## Browse the Library

1. Select **Library** in the sidebar.
2. The table lists every item you can read, with its item number, name, type, current revision,
   CAD system and status. Select a column header to sort.
3. Use **Rows per page**, **Previous** and **Next** to page through large libraries.

![Library table with four items](images/20-library.png)

### Filter the list

1. Select **Filters**.
2. Type an item-number or name pattern (regular expressions are allowed, for example `^PART-`).
3. Select **Search**. Select **Clear** to remove the filters.

The ▾ arrows in the **Type**, **CAD system** and **Item status** headers filter by one or more
values.

![Library filters for item number and name](images/21-library-filters.png)

### Save a view

Choose the columns with **Columns**, the row density with **Compact rows**, then select
**Save view…** to keep the layout. Pick saved views from **View**. Administrators can publish a
view for all users.

### Inspect an item without leaving the list

1. Select a row (or move to it and press `Space`). The inspector opens on the right with a 3D
   thumbnail, status, lifecycle, checkout, processing state and overall dimensions.
2. Use the **BOM**, **Where used** and **History** tabs for a quick look.
3. Select **Open revision**, double-click the row, or press `Enter` to open the full revision
   workspace (see [Work with a revision](04-revision-workspace.md)).

![Library inspector showing the Motor mount assembly](images/22-library-inspect.png)

Each row also has a **⋯** menu (or right-click, or `Shift+F10`) with shortcuts such as
**Open preview**.

## Engineering search

Engineering search understands engineering criteria in plain words, for example
*"mounting bracket"*, *"parts with holes"* or *"aluminum parts heavier than 2 kg"*.

1. Select **Engineering search** in the sidebar (or the **Engineering search** button on the
   Library page).
2. Type what you are looking for and select **Search**.
3. Under **Current item revisions**, check how Modelryx understood the query. Each recognized
   criterion is a chip; select **×** to drop one.
4. Narrow the results with **Add or replace a filter on these results** and **Refine results**,
   or open **Advanced filters** for exact fields.
5. If the interpretation was wrong, open **Report or correct this interpretation**.

![Engineering search for "mounting bracket"](images/25-engineering-search.png)

Without an AI gateway, a built-in deterministic parser interprets the query; the page says so.
With an AI gateway configured, free-form questions are interpreted more flexibly.

## Recent and Favorites

- **Recent** lists the items you viewed most recently. The **My activity** tab lists what you
  did, such as check-ins and approvals.
- **Favorites** lists items saved for quick access. Both lists can be searched and sorted.
  This version of the web app shows favorites but has no button yet to add one.

![Recent page with recently viewed items](images/26-recent.png)

## Quick search and Ask Modelryx

- The search box in the top bar (press `/`) searches item numbers, names and files from any page.
- **Ask Modelryx** (`Ctrl+K`) answers questions such as *"where is PART-000002 used?"*. It is
  read-only. See the [Ask Modelryx user guide](../ai/user-guide.md).

![Ask Modelryx page with suggested questions](images/70-ask-modelryx.png)
