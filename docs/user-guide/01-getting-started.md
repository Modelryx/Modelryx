# 1. Getting started

[User guide](README.md) · Next: [Find items](02-find-items.md)

## Sign in

1. Open the Modelryx address your administrator gave you (for a local install,
   `http://localhost:5173`).
2. Check **Server URL**. It is the address of the Modelryx API, for example
   `http://localhost:8000`. The browser remembers it for next time.
3. Enter your **Username** and **Password**. Select the eye icon to show the password while you type.
4. Select **Sign in**.

![Sign-in page with server URL, username and password](images/01-sign-in.png)

There is no self-registration. If you do not have an account, ask an administrator to create one
(see [Administration](08-administration.md#add-a-user)). After several wrong passwords the
account locks for a while; an administrator can unlock it.

## Find your way around

![Home page with sidebar, top bar and My work tiles](images/03-home.png)

The screen has three parts:

- **Sidebar (left).** Grouped links:
  - *Product data*: **Library**, **Engineering search**, **Favorites**, **Recent**.
  - *My work*: **Workspace**, **New item** and **Engineering changes** (designers),
    **Reviews** (reviewers), **Processing**.
  - *Tools*: **Ask Modelryx**, and **Administration** for administrators.
  - **Collapse sidebar** at the bottom gives the page more room. On a phone, use **Menu**.
- **Top bar.** The search box (press `/`), **Ask Modelryx** (`Ctrl+K`), the notification bell,
  the light/dark switch and your account button.
- **Page.** The content of the section you selected.

## Home

Home is the first page after sign-in. It shows:

- **My work** tiles: items you have checked out, tasks in progress, failed tasks and failed
  processing jobs. Reviewers also see **Pending reviews**. Select a tile to jump to the list.
- **Recently viewed** and **Favorites**. Select **View all** to open the full lists.
- **Open Library** and **Open workspace** shortcuts.

## Your account

Select your initials in the top-right corner to open the account menu.

![Account menu with My account and Sign out](images/04-account-menu.png)

- **My account** changes your display name or password. Changing the password signs you out
  everywhere.
- **Open-source licenses** lists the third-party components.
- **Sign out** ends the session on this browser.

## Light and dark theme

Select the moon icon in the top bar to switch to the dark theme, and the sun icon to switch
back. Until you choose, Modelryx follows your operating system setting.

![Home page in the dark theme](images/05-dark-mode.png)

## Notifications

The bell shows a badge when something needs your attention, for example a review request or an
approval of your revision. See [Review and release](06-review-and-release.md#2-the-reviewer-is-notified).
