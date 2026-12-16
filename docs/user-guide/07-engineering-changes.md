# 7. Engineering changes

[User guide](README.md) · Previous: [Review and release](06-review-and-release.md) · Next: [Administration](08-administration.md)

An **engineering change** (change order) groups the revisions of one change, records why and how
it is made, and releases all resulting revisions together. In this example, Alex plans to
enlarge the collar of the released **Drive shaft** in a new revision B.

## Before you start

Create the **resulting working revision** of each affected item first, for example revision B of
the drive shaft (see [Create a new revision](05-change-a-design.md#create-a-new-revision)). A
change links existing revisions; it does not create them.

## 1. Create the change

1. Select **Engineering changes** in the sidebar, then **New change**.
2. Fill in the change:
   - **Title** and **Reason**.
   - **Priority** and **Owner**.
   - **Effective date**, **Effectivity details** and **Superseded stock disposition**, when known.

![New engineering change with title and reason](images/63-new-engineering-change.png)

## 2. Add the affected revisions

1. Under **Affected revisions**, select **Add affected item**.
2. Type an item number or name and select **Find item**, then choose the item from
   **Search results**.
3. Check **Before revision** (the released revision is the default baseline) and choose the
   **Resulting revision**, the working revision that carries the change.
4. Describe the **Impact and disposition**, for example what happens to existing stock.
5. Repeat for every item the change touches.

![Affected item PART-000002 with before revision A and resulting revision B](images/64-ec-affected-item.png)

Under **Implementation tasks**, select **Add task** for follow-up work such as updating a
drawing or reworking stock, with an assignee and a due date.

## 3. Save, review and submit

1. Select **Save draft**. The change gets a number such as `ECO-…` and opens in its own page.
2. **Review this change** asks Ask Modelryx to check the change, released assembly impact and
   release status.
3. When the resulting revisions are ready, select **Submit for review**. Modelryx records the
   exact content versions and the before-and-after comparisons.

![Draft engineering change page](images/65-ec-detail.png)

Use **Edit draft** to change a draft and **Cancel change** to abandon it. The list on the
**Engineering changes** page can be filtered by **Status**.

![Engineering changes list](images/62-engineering-changes.png)

## 4. Approve and release

1. Each resulting revision needs its own approval, requested from the revision as in
   [Review and release](06-review-and-release.md). A change requires these approvals even when
   standalone releases do not.
2. A reviewer who is not the requester, owner or submitter approves or rejects the change package.
3. Complete the implementation tasks.
4. Select **Release change**. All resulting revisions are released together. If something
   is still missing, the change page shows the first blocker.

If the content changes after submission, select **Return to draft** and submit it again. More
detail is in [Engineering changes](../development/engineering-changes.md).
