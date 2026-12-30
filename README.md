# TDS Builder

Joins a template, BOQ, make list and the right TDS into one PDF.

## Start it
Double-click `start.bat`. The first run needs Python and internet, and takes a few minutes. The tool then opens at http://localhost:8090.

## Accounts
The first person to open the tool signs up as the **admin**. There is only one admin, and the sign-up page closes after that. The admin adds everyone else on the **Users** page and gives them the temporary password it shows. They choose their own when they first sign in.

- User: makes, edits and downloads TDS, and adds to the TDS library.
- Admin: the same, and also adds, resets and removes users.

If the admin forgets the password, run `reset-admin.bat` on the computer that hosts the tool.

Accounts are kept in the `accounts` folder. Passwords are stored scrambled, but never share that folder. Before putting the tool on a server, sign up as admin first, use HTTPS and set `TDS_HTTPS=1`.

## Add your TDS files
Open **TDS library** in the tool. Find the product and make and click **Upload TDS**. If it isn't listed, add it at the top of that page.

To add many at once, copy the PDFs into `tds_library/Product type/Make/` using the same names as in the tool.

`makes.json` is the starting list of products and makes. It comes from the Sify and CtrlS project make lists. Products and makes added in the tool are kept in `tds_library/added_makes.json`.

A make being listed does not mean it is approved for a project. Always check that project's make list.

Keep library files clean: no highlights or remarks from an earlier project, since they would appear in every new PDF. Add those in the tool instead.

## Templates
Open **Template library** to see or add first-page templates. They are kept in `template_library/Consultant`, `Customer` and `HTL format`, and appear in the Template dropdowns. On the New TDS page, **Upload new template** also saves it there. Existing templates are never replaced.

Upload a blank form. A PDF with fillable text fields gets ready boxes to type in; on any other file, click the page and type.

## Finished TDS
The first page lists every TDS that was checked and saved. They are kept in `made_tds` and are not cleared automatically. Back up that folder with the rest.

**Edit** reopens a finished TDS with everything still in place. Saving adds a new entry and leaves the original as it was. To allow this, the tool also keeps a copy of each part in `made_tds/sources`; do not delete those.

## Good to know
- Original files are only read. The tool works on copies in `work`, which it clears after 24 hours, on the next start.
- Word and Excel uploads need LibreOffice on the computer running the tool. PDF, JPG and PNG work without it.
- By default only the computer running it can open it.
