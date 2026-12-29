# **Masto OSINT Tool**

<img width="999" alt="Masto_logo" src="https://user-images.githubusercontent.com/104733166/200212151-c5eea622-adfe-4209-ad43-f667f743e5fd.png">

<br>

<div align="center">

[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)
 <img width="77" src="https://user-images.githubusercontent.com/104733166/201745432-e10240ca-a742-40d8-98e4-1b83a011d159.png">
[![security: bandit](https://img.shields.io/badge/security-bandit-green.svg)](https://github.com/PyCQA/bandit)
[![MIT License](https://img.shields.io/pypi/l/ansicolortags.svg)](https://github.com/C3n7ral051nt4g3ncy/Masto/blob/master/LICENSE)
<img src="https://img.shields.io/github/v/tag/C3n7ral051nt4g3ncy/Masto?color=bright%20green&label=Version&logo=github">
<img src="https://img.shields.io/github/stars/C3n7ral051nt4g3ncy/Masto?color=bright%20green&logo=github">
<img src="https://img.shields.io/github/forks/C3n7ral051nt4g3ncy/Masto?color=bright%20green&logoColor=white&logo=github">
<img src="https://img.shields.io/github/last-commit/C3n7ral051nt4g3ncy/MAsto?color=bright%20green&label=Last%20commit">
[![contributions welcome](https://img.shields.io/badge/contributions-welcome-brightgreen.svg?style=flat)](https://github.com/dwyl/esta/issues)
[![PyPI version](https://badge.fury.io/py/masto.svg)](https://badge.fury.io/py/masto)

</div>

<br>

## 🐘 **About Masto**

**Masto finds and reads [Mastodon](https://joinmastodon.org) and fediverse accounts and servers.** No account, no API key.

- Give it a **username**: it asks every server in its list at once, and says which accounts look like the same person and why.
- Give it an **account**: it reads the whole public profile, the exact signup time and the posting habits.
- Give it a **server**: it shows who runs it, how to contact them, how big it is and which servers it blocks.

<img alt="A Masto scan of a fictional username" src="https://raw.githubusercontent.com/C3n7ral051nt4g3ncy/Masto/master/docs/scan.svg">

*The accounts in this picture are fictional.*

<br>

## 🆕 **What's new in v3**

Masto was rewritten from scratch.

| | v2 | v3 |
|---|---|---|
| **What you can type** | a username or a server | also an account (`user@server`) or a profile link |
| **A server does not answer** | shown as "not found" | listed at the end, with the reason |
| **A dead or slow server** | could hold up the whole scan | the scan finishes without it |
| **Servers missing from the list** | found through one big server | found through four, then asked directly |
| **Deleted or suspended accounts** | not shown | shown |
| **Same person on several servers?** | up to you | `Proof`, `Hint` or `Claim`, with the reason |
| **Signup date** | the day | to the second, on accounts with a recent ID |
| **Posting hours, apps, aliases** | no | yes |
| **Look-alike domains** | no | flagged |
| **Reports** | no | HTML, JSON and CSV |
| **Tor and proxy** | no | yes |

Also different: Masto needs Python 3.10 or newer, and `masto -u` no longer asks for another username at the end. Type `masto` alone for the interactive mode.

**3.0.1**: a hostile server can no longer crash or freeze a scan.

<br>

## ⬆️ **Upgrade to v3**

With pip:

```bash
pip install --upgrade masto
```

With pipx:

```bash
pipx upgrade masto
```

From a clone:

```bash
git pull
pip install .
```

Then run `masto -V`. It should say `Masto 3.0.0` or higher. If you get an error instead, you still have v2: see **If it does not work** just below.

Your v2 commands (`-u`, `-user`, `-i`, `-instance`) still work.

<br>

## 🛠️ **Installation**

Masto needs Python 3.10 or newer.

```bash
pip install masto
```

On a Mac, [pipx](https://pipx.pypa.io) is the easiest way. It also works on Linux:

```bash
brew install pipx
pipx ensurepath
pipx install masto
```

Then open a new terminal window and type `masto`.

From GitHub:

```bash
git clone https://github.com/C3n7ral051nt4g3ncy/Masto.git
cd Masto
pip install .
```

To run it from a clone without installing it: `pip install -r requirements.txt`, then `python3 masto.py`.

**If it does not work**, use `pipx` as above:
- `pip` keeps v2: your Python is older than 3.10. On macOS, Apple's `python3` is usually 3.9. Remove v2 first with `/usr/bin/python3 -m pip uninstall masto`.
- `externally-managed-environment`: your Python comes from Homebrew or from your Linux system, which do not let `pip` install programs directly.

<br>

## 👨‍💻 **Usage**

Type what you have. Masto works out what it is.

```bash
masto Gargron                      # a username, on every server at once
masto @Gargron@mastodon.social     # one account in depth (a profile URL works too)
masto infosec.exchange             # a server
masto                              # interactive mode
```

In interactive mode, type a number after a scan to open that account in depth.

| Option | What it does |
|---|---|
| `-w`, `--wide` | also scan the servers of the joinmastodon.org directory |
| `-o FILE` | save to `.html`, `.json` or `.csv`, and print the SHA-256 of the file (can be repeated) |
| `--json` | print JSON, for `jq` or another tool |
| `-q`, `--quiet` | no banner |
| `-e`, `--explain` | say what each piece of data reveals |
| `--posts N` | posts to read on a profile (default 40, more gives better posting hours) |
| `--tor`, `--proxy URL` | go through Tor or another proxy, DNS lookups included. If the proxy is down, nothing is sent |
| `--avatars` | put the avatars in the HTML report. Off by default: you do not know what is in them |
| `-t SEC` | wait this long for every server, even the slowest |
| `--servers FILE` | use your own list, in the format of `fediverse_instances.json` |
| `--check-servers` | find dead servers in the list |

`-u`, `-user`, `-i` and `-instance` from v2 still work. The exit code is `0` when something is found and `1` when nothing is.

<br>

## 🚀 **What Masto finds**

**On a username**
- Accounts on the servers of the Masto list, asked directly
- Accounts on servers that are *not* in the list, through the public search of four big servers
- Accounts that **existed and were deleted or suspended**
- Copies of a profile kept by another server when the home server is gone
- Which accounts may have the same owner, with the reason:
  - `Proof`: both sides confirm it (a move that the new account confirms, the same verified link, profiles that point at each other)
  - `Hint`: anybody could have copied it (same link, same bio, same name)
  - `Claim`: one account points at another, which does not answer. Parodies and impersonators do this too, so a claim never groups accounts
- Look-alike domains, such as `mastodon.social.something.example`

**On an account**
- User ID, followers, following, posts, last post, locked, bot, group, directory opt-out
- **Signup time to the second.** Mastodon only publishes the day, but the account ID contains the exact time (accounts with a recent ID format)
- Every row of the profile table, with the date when a link was verified
- Emails, Matrix IDs and PGP fingerprints written in the profile
- Aliases declared by the owner, and where the account moved to
- Posting hours in UTC, quiet hours, languages, apps, hashtags, most mentioned and most boosted accounts
- Avatar, header, avatar description, RSS feed and Wayback Machine link

**On a server**
- Software and version, users, active users, posts, known servers
- Contact email and the full profile of the admin
- Sign-up rules, minimum age, languages, server rules
- Which servers it blocks, when it publishes the list

<br>

## Masto Workflow

<img alt="How Masto v3 works: a username, an account or a server, and what comes back" src="https://raw.githubusercontent.com/C3n7ral051nt4g3ncy/Masto/master/docs/workflow.svg">

<br>

## ⭐ **Tool use cases**

| **Use case 1**    | **Searching for a user and bypassing the profile directory opt-out**|
| ----------------  |:------------------------------------------------------------------:|

- Tried searching via browser both terms `Webbreacher` and `@Webbreacher` **1 result** --> `@Webbreacher@mastodon.social`
- Searched `Webbreacher` on **Masto**: **3 results** --> ✅ 3 accounts found
- On the `counter.social` profile, `@Webbreacher's` settings are --> user opted to be on the profile directory = `False`, this is why the browser search didn't find the counter.social profile!

🪄 **Masto successful outcome**: **Masto found all 3 accounts**.

<br>
<br>

|**Use case 2**    | **Searching without getting a 401 error**|
| ---------------- |:----------------------------------------:|

- Many people don't want an account on Mastodon, and if you don't have an account, you can search on Mastodon, but you will only get 5 results.
- Clicking on `load more` will give you a 401 error and request for the user to log in.

🪄 **Masto successful outcome**: **You can use Masto without logging in to Mastodon**, you won't get a 401 error.

<br>
<br>

|**Use case 3**    | **Getting information on a server**:|
| ---------------- |:-------------------------------------------:|

- Ran ```masto infosec.exchange```, a well-known server where an admin approves each sign-up.

🪄 **Masto successful outcome**: **One command shows who runs the server and how to contact them (admin profile and email address), its software, its size, its rules and the servers it blocks when the list is public.**

<br>
<br>

|**Use case 4**    | **Conducted a username search for Defcon**:|
| ---------------- |:-------------------------------------------:|

- Conducted a search with Masto for the username ```defcon```, the Mastodon API returned 2 user accounts.

🪄 **Masto successful outcome**: **Masto OSINT Tool picked up after the initial API search by doing a full scan and found 4 accounts.**

<br>

## 🐘 **Mastodon.social understanding**
The **same username** can be found across different instances(servers):
- example: ```@osint@mastodon.social``` | ```@osint@mstdn.social``` | ```@osint@counter.social```
- Finding the same username on different instances does not prove it's the same person behind each account.
- Each instance can only have **one unique username** in the server. Tip: verify your account with the `<a rel="me"` attribute which confirms you are behind the account, and will help avoid or detect impersonators.

<br>


## 👤 **Testing on known users and instances**

- For a username test, try: ```masto Gargron```, the founder of [Mastodon.social](https://mastodon.social). Several servers have an account with this name. Keep in mind that the same username doesn't prove that they all belong to him.
- For a server test, try: ```masto infosec.exchange```

<br>

## :white_circle: **How reliable is a result?**
- Mastodon has no global search. The Mastodon team explains it this way:
> There is no global search, the server will reply with what it knows about. If it has not encountered the account, it will not return it in search results.

- This is why Masto asks each server directly. The idea came from [@Webbreacher](https://github.com/WebBreacher).
- Masto never turns a silence into a "not found". Servers that did not answer are listed at the end of each scan, with the reason: **the account may exist there**.
- A server that is not in the list, not in the directory (`--wide`) and unknown to the four big servers will be missed. If you have its name, ask for `username@server`.

<br>

## Community mentions about Masto

- <img width="33" src="https://user-images.githubusercontent.com/104733166/216791505-929a73be-cd20-4f6d-a6ac-a36c25426edd.png"> Featured on the [UK OSINT](https://www.uk-osint.net/mastodon.html) website. UK OSINT is headed by [Neil Smith](https://twitter.com/UKOSINT), a true OSINT legend who has been using the internet as an investigative tool for well over 20 years.


- <img width="33" src="https://user-images.githubusercontent.com/104733166/210180709-87e0bc2e-a228-4b05-b026-6119b6c19073.png"> Featured in [Week in OSINT](https://sector035.nl/articles/2022-45) `#2022-45` by [@Sector035](https://github.com/Sector035) 

- <img width="33" src="https://user-images.githubusercontent.com/104733166/210180760-3e26b745-8796-4a0d-a723-8aa313731346.png"> Featured in the [OSINT Stuff Tool Collection](https://cipher387.github.io/osint_stuff_tool_collection/) by [@cipher387](https://github.com/cipher387) 

-  <img width="33" src="https://user-images.githubusercontent.com/104733166/210180596-6f3efce3-6966-4759-91fa-f31020383bcd.png"> Mentionned by [@DailyOsint](https://twitter.com/DailyOsint/status/1604827757426475008?s=20&t=W0v5uwWLaXgtQ1Ncn3G0Qg) 

- <img width="33" src="https://user-images.githubusercontent.com/104733166/210181085-67d0a680-a725-4cfc-8b55-1839aa930d60.png"> Mentionned by [@Treadstone71](https://twitter.com/Treadstone71LLC) 

- <img width="33" src="https://user-images.githubusercontent.com/104733166/212393361-84eb5aef-4565-4d87-9417-4ceee927c5c1.png"> Mentionned in this [Secjuice investigation](https://www.secjuice.com/mastodon-child-porn-pedophiles)  

- <img width="33" src="https://user-images.githubusercontent.com/104733166/224481685-a49857be-090e-4e36-99e7-ede1937fdd00.png"> Mentionned in [MAG'OSINT March 2023 Issue](https://www.aege.fr/global/gene/link.php?news_link=2023113354_mag-osint-13-aege.pdf&fg=1)  



<br>

## 🙏 **Thanks**!

<img width="33" src="https://github.com/user-attachments/assets/5ed20401-76dd-49c9-8184-0690607ac7f6"> A great big thanks to [@hippiiee](https://github.com/hippiiee) for radically changing Masto's speed, by adding asynchronous functions to run multiple requests at the same time ! 

<img width="33" src="https://user-images.githubusercontent.com/104733166/201990127-2b7b4f03-ba6a-43fa-a8ef-7ba164685ee2.png"> Huge thanks to [@EduardSchwarzkopf](https://github.com/EduardSchwarzkopf) for all his contributions to **Masto OSINT Tool**.

<img width="33" src="https://user-images.githubusercontent.com/104733166/201990241-3dfd2022-7eab-4c57-88e5-3567376b84fa.png">  Thanks to [@Webbreacher](https://github.com/WebBreacher) for his input, help and ideas. I learn a great deal from him, and he is a great instructor & inspiring person.

<img width="33" src="https://user-images.githubusercontent.com/104733166/204681183-8702ba59-3419-4f8d-a3a3-18f5b7b441a3.png"> Thanks to [sthierolf](https://github.com/sthierolf) for contributing

<img width="33" src="https://user-images.githubusercontent.com/104733166/201990360-337c1d05-031a-4210-ae34-80503bae1981.png">  Thanks to [@Roman-Kasianenko](https://github.com/Roman-Kasianenko) for his help.


<br>

## 📝 **License**

[MIT License](https://opensource.org/licenses/MIT) <br>
*Tool made for the OSINT and Cyber community, feel free to contribute  **```code```** .*

<img width="66" src="https://user-images.githubusercontent.com/104733166/200310377-be6d8187-8366-4968-b730-a5c215b310ec.png">

---

## **Maltego Transform**

A Maltego transform was made at the beginning of March 2025. Version 2, from December 2026, works with Masto v3. You can find the instructions here: https://github.com/C3n7ral051nt4g3ncy/Masto_Maltego_Transform
