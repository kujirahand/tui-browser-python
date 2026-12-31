# KTBrowserPy

English | [日本語](README-ja.md)

`ktb` is a small web browser that runs inside your terminal. You can read pages and follow links.
It is built to run anywhere Python runs (Windows, macOS, Linux).

Screenshots of pages actually opened in ktb are available in the [Gallery](docs/gallery.md).

- The version featured in the AI API book is available [here](https://github.com/kujirahand/tui-browser-python/tree/v0.0.1).
- Golang version is [here](https://github.com/kujirahand/kt-browser/).
- A homemade GUI browser (not a TUI) is available as [Asagao](https://github.com/kujirahand/asagao-browser).

## Launch

[uv](https://docs.astral.sh/uv/) is required.

```sh
uv run ktb.py
uv run ktb.py https://www.python.org/   # to specify the page to open
uv run ktb.py --no-images               # to start without fetching images
```

If you have [just](https://github.com/casey/just) installed, you can also launch it like this:

```sh
just run
just run https://www.python.org/
```

### Installing the ktb command

```sh
uv run ktb.py --install
```

After this, you can launch it from any folder with `ktb` or `ktb https://www.python.org/`.
It uses `uv tool install` to put a copy of the program in a dedicated environment.

- If another `ktb` command is already on the PATH, it shows its location and aborts.
- If the installation directory is not on your PATH, follow the on-screen instructions.
- After updating the source code, run the same command again to apply the changes.
- To remove it, run `uv tool uninstall tui-browser-python`.

## Usage

The screen is laid out as follows.

- Top bar: shows `{HTML title} | URL`.
- Body: the content of the page.
- Bottom bar: buttons `[●] 再読込` (Reload), `[←] 戻る` (Back), `[→] 進む` (Forward), `[i] URL/検索語句入力` (URL/search input), `[:] コマンド` (Command), `[q] 終了` (Quit). Clicking one performs that action. To the right of the buttons come the display range (such as `[本文のみ]` (Body only)) and the status or error display. The bottom bar is always a single line; when the terminal is too narrow, the right side (the status display) is omitted.

The URL input field appears above the body, and the command suggestions and input field appear between the body and the bottom bar, only when needed (before a page is opened, the URL input field stays visible).

Enter a URL in the input field and press Enter. `https://` can be omitted.
Links are shown with two-digit numbers, like `[01]description` (three digits from number 100 on). Typing a two-digit number in the body (e.g. `03`) jumps to that link without pressing Enter. If you press a non-digit key after the first digit, the digit you typed is discarded. In the URL input field, you can still enter a number and press Enter as before (`01` and `1` are the same link; links numbered 100 and above are opened this way). Clicking also follows a link. Valid links are shown in blue with an underline (inside headings, they keep the heading's text color and only get an underline). Things that cannot be followed, such as `mailto:`, are shown as plain text.
The link number `[01]` is highlighted with white text on a yellow background.
In the input field and in commands as well, input consisting only of digits is always treated as a link number.
Words that are not URLs (such as `python tutorial` or `programming`) are searched with [DuckDuckGo Lite](https://lite.duckduckgo.com/lite/).

When a page opens, the focus moves to the body. You can type the (two-digit) numbers directly.
To enter another URL, press Ctrl+L or use `[i] URL/検索語句入力` (URL/search input) in the bottom bar to bring up the input field. Pressing Esc to return to the body hides the input field.

| Key | Action |
|---|---|
| Ctrl+P | Back |
| Ctrl+N | Forward |
| Ctrl+R | Reload |
| Ctrl+T | Switch between body-only display and whole-page display |
| Ctrl+L | Select the input field |
| Ctrl+G / Ctrl+I | Toggle images ON and OFF |
| Esc | Select the body (cancel command mode) |
| : | Enter command mode (while the page content has focus) |
| Two digits | Open the link with that number (while the page content has focus. e.g. `03`) |
| ↑ ↓ PageUp PageDown | Scroll |
| k j | Scroll up / down one line at a time (while the page content has focus) |
| h l | Scroll up / down one screen (page movement; while the page content has focus) |
| Ctrl+Q | Quit |

### Command mode

While the page content has focus, press `:` (the full-width `：` also works) or click `[:] コマンド` (Command) in the bottom bar, and a command input field appears at the bottom of the screen.
Above the input field, command suggestions (`[back]` `[forward]` `[reload]` `[toggle]` `[open]` `[q]`) are listed.
Clicking a candidate runs that command. Only `[open]` puts `open ` in the input field, so continue by typing a URL.
Type a command and press Enter to run it and return to the body. Esc cancels.
While the input field (URL input field) has focus, `:` is entered as an ordinary character.

| Command | Action |
|---|---|
| `:q` / `:quit` | Quit |
| `:back` | Back |
| `:forward` | Forward |
| `:reload` | Reload |
| `:toggle` | Switch between body-only display and whole-page display |
| `:open URL` / `:o URL` | Open a URL |
| `:number` | Open the link with that number (e.g. `:3`) |
| `:submit` / `:submit N` | Submit the first (N-th) form |
| `:fill Fnumber value` | Put a value in a form field (e.g. `:fill F1 python`) |

An error is shown for a command that does not exist, or for a command that takes no arguments but is given one.

### Forms

Input fields and buttons inside a `<form>` are numbered `[F1]`, `[F2]`, … and displayed with an underline. Like links, the numbers start from 1 within the displayed range.

| Display | Field | When clicked |
|---|---|---|
| `[F1]q: ____` | Text, password (hidden with `●`), textarea, etc. | An edit line opens at the bottom of the screen. Enter confirms, Esc cancels |
| `[F2][x] name` / `[F2][ ] name` | Checkbox | Toggles ON/OFF |
| `[F3](●) name` / `[F3](○) name` | Radio button | Selects it and deselects the others with the same name |
| `[F4]name: item` | Choices (select) | Switches to the next item |
| `[F5][Submit]` | Submit button | Submits the form |

You can also enter values with `:fill Fnumber value` in command mode. For a select, specify the item's value or its display name.
`:submit` submits a form without pressing a submit button (with a number, the form at that position).
Entered values are kept when you switch between body-only display and whole-page display, and are cleared when you open another page.
A form with `method="post"` is sent with POST; any other is sent with GET (the query is appended to the destination URL). While sending, `送信中: URL` (Sending: URL) is shown at the bottom of the screen.
If a submit button has `formaction` or `formmethod`, those are used when submitting with that button.
While a POST is being sent, the next POST submission is not accepted until the result arrives (to prevent double submission).
Even in the body-only display, the fields of the same form that lie outside the body (such as hidden fields) are included in the submission.

To protect passwords, the following measures are taken:

- Password fields are hidden with `●` in both the body and the edit line.
- `:fill` cannot enter passwords (because the input would not be hidden). Click the field and type in the edit line.
- A form that contains a named, non-disabled password field is not submitted with GET (the password would end up in the URL and remain in history, etc.).
- A form that contains a named, non-disabled password field is not submitted from an https page to an http (unencrypted) destination.

### Body-only display

When a page is opened, only the body is shown, without menus and the like. The current display is indicated by `[本文のみ]` (Body only) or `[ページ全体]` (Whole page) at the bottom of the screen.
Link numbers start from 1 within the displayed range, so they change when you switch.

- Headings are shown at different levels by the number of `#` (h1 is `#`, h6 is `######`) and by background color. h1 is orange and h2 is green.
- Tables that do not fit the screen width are shown one row at a time in the form "column name: value".
  A table without headings (`th` or `caption`) is shown as plain text, with the cell contents in order.
- A link to `#heading` jumps to that position without fetching the page again. If the destination is outside the body, the display switches to the whole page.

### Images

In terminals that support kitty's image display method (Unicode placeholders) or Sixel,
an image is shown below `[画像: 説明]` ([Image: description]). Support is detected automatically at startup.
In terminals that do not support it, only text is shown as before, and images are not fetched.

- PNG, JPEG, GIF (first frame only), and WebP are displayed. SVG and others remain text only.
- Up to 50 images are fetched per page. Images over 5MB or 25 megapixels, and images smaller than 32 pixels in height or width, are not displayed.
- Images are shrunk to fit the screen width and a height of 20 lines. Images inside a table are shown together below the table.
- Ctrl+G / Ctrl+I or `--no-images` turns images OFF. While OFF, images are not fetched, which keeps image-heavy pages light.
  `[画像OFF]` ([Images OFF]) is shown at the bottom of the screen. Pressing Ctrl+G / Ctrl+I again fetches the images of that page anew.

### Cookies

Cookies returned by a site are accepted and sent on subsequent requests to the same site (pages, form submissions, images, redirects). You can browse while staying logged in.
It follows the standard policy, so cookies are not sent to other hosts, and expired cookies are not sent.

- A cookie without a `Domain` attribute is sent only to that host, not to subdomains. A cookie with an explicit `Domain` attribute is sent to that scope (including subdomains).
- Cookies whose `Domain` is set to a public suffix such as `co.uk` or `com` (only the major ones are supported; the list is not complete) are rejected.
- When used by several processes at the same time, each save reflects only the cookies you changed (added, changed in value, or deleted) onto the latest contents of the save file, so cookies saved by another process are not lost and your own deletions are reflected. However, if you change the same cookie at the same time as another process, the content saved first remains, and the later save is not applied to that cookie.
- The save location is `~/.local/share/ktb/cookies.txt` (Netscape format). If you set a path in the environment variable `KTB_COOKIE_FILE`, that file is used.
- Session cookies with no expiry are also saved, so you stay logged in after a restart.
- The save file's permissions are set to `0600`, readable and writable only by you.
- To delete cookies, remove this file.
- Browsing continues even if saving or loading fails (in that case, cookies are kept only while running).
- There is no feature to list or edit cookies.

## Configuration

The configuration file is `~/.config/ktb/config.toml` (`$XDG_CONFIG_HOME/ktb/config.toml` if the environment variable `XDG_CONFIG_HOME` is set, or the file at the path given in the environment variable `KTB_CONFIG_FILE`). KTB works without the file.

```toml
[ui]
language = "ja"
```

The display language can be `en` (English), `ja` (Japanese), `zh` (Chinese), or `ko` (Korean).
When `language` is omitted, it is decided by checking the following in order. If none of them is available, it is `en`.

1. `[ui] language` in the configuration file
2. Environment variables (`LANGUAGE`, `LC_ALL`, `LC_MESSAGES`, then `LANG`)
3. The OS locale

## Limitations

- Only HTML and plain text over http and https can be opened (up to 5MB).
- HTTPS certificates are verified against the OS certificate store using [truststore](https://truststore.readthedocs.io/).
- CSS, JavaScript, and in-page search are not supported.
- Form submission uses only `application/x-www-form-urlencoded`. Forms that specify `multipart/form-data` or the like are also sent in this format.
- File-selection fields, reset buttons, and `type="button"` buttons are not supported.
- Reloading a page that was opened with POST fetches the same URL again with GET.
- Input fields outside a `<form>` (including those associated through the `form` attribute) are not treated as form fields.
- Editing a textarea is single-line input (line breaks cannot be entered in the edit line).
- Multiple-selection selects (`select multiple`) cannot be edited. They can be submitted as long as the default selection is left as is.
- An `input type="image"` button is sent as `name=value` (the x/y coordinates of the click are not sent).
- A form with too many fields (over 500) or choices (over 1000 in one select) to read completely is not submitted.

## Development

```sh
uv run pytest
just test   # if you use just
```

- `ktb.py`: the launch file.
- `tui_browser/browser_core.py`: HTML parsing, URL resolution, history. Independent of the screen and networking.
- `tui_browser/i18n.py`: display language detection and UI strings (en/ja/zh/ko).
- `tui_browser/installer.py`: installation of the `ktb` command.
- `tui_browser/app.py`: the screen (Textual), networking (urllib.request), and images (Pillow and [textual-image](https://github.com/lnqs/textual-image)).

The tests do not connect to external sites.
