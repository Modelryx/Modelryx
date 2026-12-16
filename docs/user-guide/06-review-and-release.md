# 6. Review and release

[User guide](README.md) · Previous: [Change a design](05-change-a-design.md) · Next: [Engineering changes](07-engineering-changes.md)

A revision goes from **Working** to **Released** through an approval. In this example, Alex
(designer) asks for approval of the **Drive shaft**, Sam (reviewer) approves it, and Alex
releases it.

Your administrator decides how many approvals are needed and how long reviewers have. Whether a
release needs an approval at all is a server setting.

## 1. Request approval (designer)

1. Open the working revision and select **Request approval**.
2. Read **Before you continue**. It shows whether processing is still running or failed for this
   content version, and whether released assemblies reference this revision. Use **View jobs**
   and **View where used** to check.
3. Choose a **Reviewer group**, or keep **Any eligible reviewer**. The number of reviewers in each
   group is shown; a group without reviewers cannot be chosen.
4. Under **What should reviewers verify?**, tell the reviewers what to look at.
5. Select **Request approval**.

![Request approval dialog with reviewer group and instructions](images/40-request-approval.png)

The request is tied to the **current content version**. If you change the revision afterwards,
the reviewers still see the version they were asked to review, and you need a new request for
the new version.

![Review request submitted](images/41-approval-requested.png)

To take a request back, use **Withdraw review request** on the revision before anyone decides.

## 2. The reviewer is notified

Reviewers in the chosen group get a notification, and their Home page shows the request under
**Next reviews** and in the **Pending reviews** tile.

![Reviewer's Home with one pending review](images/42-reviewer-home.png)

![Notification: review requested for PART-000002 Rev A](images/43-notifications.png)

## 3. Review in the Review inbox (reviewer)

1. Select **Reviews** in the sidebar (or **Open revision** in the notification).
2. The **Review inbox** lists each request with the item, revision and version, the designer's
   note, the processing state, approvals so far and the due date. Use **Needs decision** and
   **Overdue** to focus, and the search box to find a request.
3. Check the design before you decide:
   - **Open model** opens the exact version in the 3D viewer.
   - **Open revision** opens the revision workspace.
   - **Compare versions** and **Compare revisions** show what changed.
4. Select **Approve** or **Reject**.

![Review inbox with the Drive shaft request](images/44-reviews.png)

When you approve:

1. Enter the **Approval evidence**: what you checked and why it is acceptable.
2. If processing finished with warnings, review them and tick
   **I reviewed and accept the processing warnings**.
3. Select **Record approval**.

![Approve revision dialog with evidence and warnings checkbox](images/45-approve-dialog.png)

When you reject, describe the **Required rework**. The designer is notified so they can fix the
design and request approval again.

If you will be away, open **Absence delegation** at the top of the inbox to let a colleague
decide in your place.

## 4. Release the revision (designer)

1. The designer is notified that the review was approved.
2. Open the revision. The chips now show **Approval: Approved**, and the primary button is
   **Release revision**.
3. Select **Release revision**, read the summary and confirm with **Release revision**.

![Notification: review approved](images/47-notifications-approved.png)

![Approved revision with the Release revision button](images/48-revision-approved.png)

![Release revision dialog](images/49-release-revision.png)

The lifecycle chip changes to **Released**. A released revision can no longer be edited; to
change the design, [create a new revision](05-change-a-design.md#create-a-new-revision).

![Released Drive shaft revision A](images/50-revision-released.png)
