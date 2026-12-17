# Baton for Mac

On Apple silicon with macOS 14 or later, install the [menu bar app](Casks/exchange-mail-app.rb).

```sh
brew install --cask d0lb33/mail/exchange-mail-app
open "/Applications/Exchange Mail.app"
```

The existing app bundle name and Homebrew tokens stay the same for upgrades.
Use the envelope in the menu bar to browse cached mail, adjust sync and review
send requests. In **General & updates**, enable automatic updates and leave
**Stable** selected for official releases. Choose **Beta** to include previews.

## Already using the CLI?

Keep the CLI installed. Finish any pending approvals and quit the AI apps
you want to connect. Review **Upgrade from Homebrew** on first launch and
choose **Upgrade selected**. Reopen those apps once. Your existing `outlook`
connections keep their names and permissions. [Mac setup and migration](https://github.com/@REPO@/blob/main/native/README.md)

## Terminal only

Install the [formula](Formula/exchange-mail.rb) if you prefer the command line.

```sh
brew install d0lb33/mail/exchange-mail
baton setup
```

To update an existing CLI, run `brew update && brew upgrade d0lb33/mail/exchange-mail`.
This keeps your setup and does not install the desktop app.
[Baton CLI and MCP guide](https://github.com/@REPO@#install-the-cli)
