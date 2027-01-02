# Privacy

Sentient is built so that your assistant's data stays yours. There is no Sentient account and no Sentient server.

## What stays on your computer

Everything Sentient keeps lives in `~/.sentient` on your own disk: chats, memories and what Sentient believes about
you, tasks and their results, skills, files it creates, and settings. Keys and tokens are kept in your operating
system's keychain, not in that folder. **Sentient itself sends no analytics or telemetry.**

To erase everything, quit Sentient and delete `~/.sentient`. Remove saved keys from your system keychain under the
service name `sentient`.

## What leaves your computer, and only when you set it up

| You choose to... | What is sent, and to whom |
|---|---|
| Use a **local model** (Ollama, LM Studio) | Nothing. Prompts stay on your machine. |
| Switch the model menu to **Local only** | Nothing goes to any AI model outside this computer, whatever else is set up: Sentient refuses a cloud model before sending anything, including backup models, a chat's own model, tasks, memory search and voice. A local model only counts when its address is this computer, and Ollama's cloud models count as cloud. Connected apps and web tools still reach the internet when you use them. |
| Use a **cloud model** | The conversation, relevant memories and tool results for each request go to that provider (for example Anthropic or OpenAI) under their terms. |
| Turn on **Claude through your Claude Code** (experimental) | Sentient starts the Claude Code program already on your computer for each chat reply, and Claude Code sends the conversation, relevant memories and tool results to Anthropic under your own Claude Code login and Anthropic's terms. Sentient never reads, copies or keeps your Claude login or anything in your `.claude` folder, leaves API keys and other sign-in settings out so Claude Code always uses the plan you signed in to, and Claude Code's own tools stay off: anything it wants done goes through Sentient's tools and approvals. Only your chats use it, never background work. Off until you turn it on. Claude Code always tells Claude the email of the Claude account you signed in with and the folder it runs in; Sentient can't turn that off. In an incognito chat that doesn't use your memory, Sentient tells Claude to ignore those details and takes that email out of replies and actions. |
| Use your **Claude plan's API credits** | The same as any Claude model: requests go to Anthropic with your API key. Sentient never asks for your Claude account login. |
| **Connect OpenRouter** | You sign in on openrouter.ai in your browser and OpenRouter hands Sentient a key for your account, kept in your keychain. Requests then go to OpenRouter, which passes them to the company that runs the model you picked. The model list is fetched from openrouter.ai once connected. |
| **Sign in with ChatGPT** | You sign in on chatgpt.com in your browser and allow Sentient to use your ChatGPT Plus or Pro plan. The first time, OpenAI registers Sentient for your account with a random id for this computer (not your name or email). The sign-in is kept in your keychain and renews on its own. Requests then go to OpenAI (`api.openai.com`) and are not stored there (`store: false`). Usage counts against your plan; see or limit it at chatgpt.com/settings/usage. Sign out removes the sign-in and asks OpenAI to cancel it. |
| Use **Nous Portal** | Requests go to Nous Research with your Nous Portal key. |
| **Connect an app** (Gmail, Slack, Notion...) | Sentient talks directly to that app's servers with your own login. |
| Use **web search, weather, maps or news** | Your query goes to that service. Web search asks DuckDuckGo by default. When it has no answer, Sentient asks Brave, Mojeek and Startpage, one at a time, until one does, leaving out those its search library has switched off for now; the search result says who answered. |
| Let Sentient **use the browser** | It visits the sites the task needs, in its own browser profiles (each in `~/.sentient/browser/profiles/<name>`, with its own sign-ins). You sign in yourself; Sentient never types passwords or card numbers, and asks before it types a bank or ID number into a page. When you do that, or press Take over, Sentient waits, and what you type in a password, card or ID field is not shown to the AI model. Settings > Browser lists the websites you signed in to there; Sign out deletes their cookies and stored data. For that, Sentient remembers the addresses (not the pages) of the sites its browser showed. Cookies that end when a browser closes are kept in memory until Sentient quits, never on disk. Deleting a profile deletes its folder. |
| **Show Sentient a task** | While you show it, Sentient notes what you click, type and choose in that window, and nothing outside it. Passwords, card numbers, codes and everything in a sign-in form are never noted. The steps stay in memory until you press Done; then they are saved in the skill's folder on this computer, with what you typed as examples. The model that names the skill sees the names of the buttons and fields, not what you typed. |
| Let Sentient **attach to a browser you started** | Sentient connects to that browser's DevTools port, only on this computer (`127.0.0.1` or `localhost`; other addresses are refused). It works in a tab of its own, but can see the titles and addresses of your open tabs. While the port is open, any program on your computer can control that browser, so start it that way only when you need it and with a separate profile. Disconnecting never closes your browser. |
| Pair **Telegram or Discord** | Messages in paired chats pass through Telegram's or Discord's servers. |
| Link **WhatsApp** | Sentient becomes a linked device on your account, like WhatsApp Web. Messages in your "Message yourself" chat (and any chat you pair) pass through WhatsApp's servers, end-to-end encrypted as usual. The link's keys are kept in `~/.sentient/whatsapp`; Disconnect removes them and unlinks Sentient. This is not an official WhatsApp product, so WhatsApp could limit an account that uses it. |
| Let Sentient **read along in WhatsApp** | Another linked device, on the Phone page, that only reads: messages of chats with one person, your own too, are kept on this computer after codes, passwords and bank details are left out. Groups are never kept and nothing is sent. The link's keys are in `~/.sentient/whatsapp-reader` and in no backup. It isn't an official way in, so WhatsApp can restrict or block your number. Off until you turn it on. |
| Pair a **phone or glasses** | Traffic stays on your home network, encrypted. This is off until you turn it on. |
| Create a **webhook** | Whoever has its secret link can start the tasks you attached to it. |
| Use **push to talk or dictation** (global shortcuts) | Your speech is turned into text on this computer, even if you chose a cloud service for voice chats. The recording is kept only in memory and is gone once it is transcribed. Push to talk sends the text to Sentient like a typed message. Dictation leaves your computer only when you pick "Polish" in Settings > Voice: then the text goes to your fast model (to the cloud if that model is a cloud one). To type your words, Sentient puts them on the clipboard for a moment, presses paste, and puts back what you had copied; a clipboard history (such as Windows' Win+V) may keep a copy. |
| **Record a meeting** | Your microphone and, on Windows, the sound this computer plays are turned into text on this computer (on macOS and Linux only the microphone is recorded for now), even if you chose a cloud service for voice chats, and never saved. To write the notes, the text goes to the model you chose for chats; the window that starts the recording names it, says if it runs here, and names any cloud model you set as its backup. A tap on paired smart glasses records a conversation the same way: the sound goes to this computer over your own network, encrypted, and the same rules hold. There is no window on the glasses to name the model that gets the text, so look at it once: press Record a meeting on the Meetings page, read the window, and close it. |
| Turn on the **terminal** | Commands run on your computer as you, so a command you approve can reach the internet (for example `git push`) or change files outside the folders you allowed. Off until you turn it on. |
| Turn on **ntfy** | The text of each suggestion goes to the ntfy server you set, and from there to your phone. With your own server it stays on your devices. Off until you turn it on. |
| Turn on **signals** | Local rules read your mailbox, project journals, tasks, coding sessions and browser history on this computer. With `signals.github` on, GitHub is asked for your open reviews and issues through `gh`. Open duties and findings about the projects you list in `worklog` go to your chosen model at a check-in, and up to six new lines of their journals go along to be sorted: decisions, rules and preferences become memories, open work becomes a duty; mail, browser and other projects never do either. If the files in `worklog.secret_files` can't be read, nothing is read, shown or sent. Off until you turn it on. |
| Turn on **`signals.read_sessions`** | From that day on, what you type to Claude Code and, with `worklog.codex_dir`, to Codex is read once on this computer. Code leaves out private projects, commands, pasted passages, bare codes and anything copied from your mail; a model on this computer picks the few messages that matter. Of projects you share, those go to the check-in's model, at most 12 lines and 3,600 characters at a time, without secrets, each with the end of the assistant's message it answers. The database keeps an id, a time and a state for each message, not its words; the words of a message that isn't picked are gone once it was read. Old sessions are only read when you or the model you chat with looks something up (`sentient sessions`, the tool `sessions_search`): nothing is indexed, and the tool never shows a private project. |
| Turn on **`signals.read_attachments`** | When the local model reads a conversation, the files in its mails are read on this computer too: pictures, scans, PDF and Office files up to 8 MB, 40 a day, each once. A child process with little priority, time and memory reads them. Up to 4,000 characters of their words are kept for 180 days, without secrets; the files are not. No model provider sees them. |
| Turn on **`signals.calendar`** | Sentient reads your calendars every 20 minutes by their secret iCal address, which only gives read access. The address is kept in the system's keychain, and no log or error names it. Title, time and the other people's addresses of the next two weeks stay in the local database; descriptions, places and links are not kept. Before a meeting, rules on this computer put together what is open with that client (`sentient prep`). |
| Turn on **`signals.calendar_titles`** too | The timed check-in's model also sees time and title of the meetings of the next 12 hours, and a chat may ask for those of the next two weeks. A private one, or one about a private project, is only "busy". Who takes part is never sent. |
| Run **`sentient read FILE`** | Programs on this computer (tesseract, poppler, ffmpeg and the one in `voice.transcribe_command`) read the picture, scan, sheet, slides or recording. Nothing is stored or sent. |
| Turn on **your recent work** (`worklog`) | Commit messages, the last exchange of Claude Code sessions, titles of open coding agents and dated journal entries of the projects you list, and the start of changed Joplin notes and Odoo tasks from the notebooks and Odoo projects you list, go to your chosen model when you ask or at a check-in. Passwords, keys, addresses, numbers and mails copied into notes are masked, and so is every value in the files you name in `worklog.secret_files`, which are read into memory only. Other projects are only counted. Off until you turn it on. |

What `signals` keeps from the models you chose: mail, page titles and projects you did not list are read by rules and, if
you set `signals.judge_model` and `signals.translator_url`, by models on this computer; another address is refused. The
local model reads each new version of a conversation once and marks what is still open; who has to act is known from who
wrote the sentence. What it found is kept in Sentient's database on this computer, marked private. When you have to act, and only then you are told, in your language and in its words, on the screen
and through ntfy if you use it. Such a notice can't be turned into a task, because a task would show it to your model.
The mailbox is opened read-only, and the text of a mail is not stored: only its sender, and the sentence that says what to do.
Events that may be about a duty are kept for 30 days in Sentient's database on this computer, shortened to 1000 characters
and without secrets, so that a duty learned later still finds them. Lines of shared notes wait there until they are read;
of a mail that waits only its key is kept.

## Safety rails

- Sentient asks before sending, deleting, buying or running code, and purchases always ask, even if you allowed an
  action for the rest of a chat.
- Sentient always asks before a message, invite or change in an app carries a card number, an IBAN, or an Aadhaar,
  PAN, US Social Security or passport number, even if you allowed sending. The question names it by its last four
  characters, and approval messages on your phone never show the rest. It goes by patterns, so it can miss one: a
  number split up or spelled out, or one inside an attached file.
- Code that Sentient writes runs without your keys and can only read, not send.
- Commands on your computer (Settings > Terminal) are off until you turn them on and add a folder. Each command
  shows you the exact command and folder and waits for your yes, unless you listed it as never needing a question or
  set an Allow rule. Your API keys, tokens and passwords are kept out of the command's environment. Some commands are
  never run, whatever you set: formatting disks, shutting down, deleting from the registry or deleting a whole drive
  or home folder. Work Sentient starts on its own, and code it writes, can never run commands.
- Work Sentient starts on its own (suggestions, follow-up checks, the nightly memory tidy-up) can only look things up
  and change Sentient's own data, such as its memory and notes. Anything that would send, delete, buy, run code or
  change something outside Sentient is not done, whatever your approval settings say. Sentient may offer it to you
  as a suggestion to approve instead.
- Once Sentient has read something other people wrote (an email, a web page, a message, the event that started a
  task), it asks you before sending, posting, inviting people to an event, typing into a web page, running code,
  or opening a web address on a new site that could carry your data (one with extra details after a `?`, or a very
  long one). Plain addresses and sites it already opened in that chat or task open without asking, so a short,
  clean address is the one way out it doesn't check. This holds even for apps you set to Allow and with approvals
  switched off, and no email or web page can talk it out of asking. In a chat it lasts until you start a new chat; a
  task asks with a notification and waits for your yes.
- Before Sentient sends, posts, invites people, buys or deletes something, it takes a second look: everyone it sends
  to must be someone you named, in your contacts or in your memories, and every amount must be one you gave. Before a
  send, purchase, deletion or code run that would otherwise go ahead without asking, or after it read an email or web
  page, your fast model also compares the action with what you asked. That check sees only your own words in the
  chat or task and the action's details, never the email or page, and goes to whichever model you chose for the fast
  role (a local one keeps it on this computer). If anything looks off, or the check gets no answer, Sentient asks you
  first and says why, even for apps you set to Allow, with approvals off or after "Allow for 1 hour". Settings >
  Approvals & safety can turn the model part off; recipients and amounts are always checked.
- Memories that come from something other people wrote (an email, a web page, a message, a tool's result), from work
  Sentient did on its own, or from an import (a document, Hermes) wait for you in Memory > Review. Sentient doesn't
  use them anywhere until you approve them, and no email or web page can approve them for you. Ones you don't review
  are deleted after 30 days (Settings > Memory). What you tell Sentient yourself in a chat that hasn't read outside
  content is remembered as before. Summaries of such chats stay out of your other chats and out of the notes
  Sentient keeps about you (MEMORY.md), though you can still read them under Memory > Conversations.
- Photos and screenshots from your devices ask first.
- The microphone is on for push to talk or dictation only while a small bar at the bottom of your screen shows it,
  for two minutes at most, and Esc or Stop everything turns it off and throws the recording away. Dictation never
  types into a password box when Windows or macOS can tell one has focus (Linux can't tell, so check where your cursor
  is). On a Mac, Sentient needs your OK under Privacy & Security > Microphone to listen and > Accessibility to type.
- **Sharing your screen.** Sentient only takes a picture of your screen when you press Share this window
  (Ctrl+Alt+Shift+W, or Command+Option+Shift+W on a Mac) or Share a region (Ctrl+Alt+Shift+R, or
  Command+Option+Shift+R), or pick them from the tray menu. It never captures in the background. Each picture
  flashes an outline on the screen and shows in the tray, then waits in a new chat; nothing goes to a model until you
  write your question and press send. Pictures are kept in `~/.sentient/files/screens`; removing one from the message
  box deletes it, and you can delete the folder at any time. A screen can show text other people wrote, so a chat with
  a shared picture checks with you before sending anything, like a chat that read an email. You can change or turn off
  both shortcuts in Settings > General. On a Mac, macOS asks once for Screen Recording permission; until you allow it
  in System Settings > Privacy & Security, Sentient explains where and captures nothing.
- One-time codes, sign-in links and password reset links in your email are hidden from the AI, so a tricky email
  can't get them out of Sentient. You still see them when you open the email in your mail app. You can turn this off
  in Settings (Integrations, "Hide one-time codes in email").
- Only chats you paired with a code can talk to Sentient on Telegram or Discord. On WhatsApp only your own
  "Message yourself" chat (and chats you pair with a code) can; Sentient never reads or answers your other chats.

Found a problem? Please report it privately: see [SECURITY.md](../SECURITY.md).
