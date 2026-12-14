publisher connects the MT5 "Send public" button to the project's own ai/ and session/ packages (unchanged).

Flow: button -> screenshot (panel hidden) -> HeySolo\TelegramBridge\Public\*.evt -> watcher -> ai.motivation.make (caption) -> preview with Send / Cancel buttons in the bot's "Public" topic -> after Send (admins only): session.manager.send to every destination.

The "Public" topic is one of the bot's normal group topics (Admin › Reporting group): every Send public preview and result goes there. If it is missing the bot recreates it; if no group is set, the admins' private chats are used.

Setup in the bot (admin, private chat):
Admin › Public Poster › Session › ＋ Add: add a Telegram session (or /pub_session <name> to pick an existing one)
Admin › Public Poster: pick the AI preset, set the key, choose the model from the list; each destination has its own caption language
Admin › Public Poster › Destinations › ＋ Add destination: pick the platform and send the values in one message (the message is deleted right after):
  Telegram  @channel, t.me/name, t.me/c/id/topic, -100id[:topic]  (needs the Session)
  Discord   the webhook address
  Bale      BOT_TOKEN CHAT            (CHAT = @channel or numeric id)
  Eitaa     TOKEN CHANNEL             (token from eitaayar.ir, channel id or username)
  X         API_KEY API_SECRET ACCESS_TOKEN ACCESS_TOKEN_SECRET  (app permission: Read and write)
  Slack     xoxb-TOKEN CHANNEL_ID     (scopes chat:write, files:write; /invite the app to the channel)
  Mastodon  INSTANCE ACCESS_TOKEN     (scopes write:statuses, write:media; example: mastodon.social TOKEN)
  Bluesky   HANDLE APP_PASSWORD       (an app password from Settings, never the main password)
  Facebook  PAGE_ID PAGE_TOKEN        (pages_manage_posts; use a long-lived Page token; you must be a Page admin)
  LinkedIn  ACCESS_TOKEN AUTHOR       (AUTHOR = urn:li:person:ID or urn:li:organization:ID; token lasts about 60 days)
  Reddit    CLIENT_ID CLIENT_SECRET USERNAME PASSWORD SUBREDDIT  (script app from reddit.com/prefs/apps; title = caption, 300 chars)
  WhatsApp  PHONE_NUMBER_ID ACCESS_TOKEN TO_NUMBER  (Cloud API, single recipient, 24-hour window)
  Instagram IG_ACCOUNT_ID ACCESS_TOKEN IMGBB_KEY     (Business/Creator account; photo only; image hosted 15 min on imgbb)
  Threads   THREADS_USER_ID ACCESS_TOKEN IMGBB_KEY  (threads_content_publish; text-only posts also work)
  Pinterest ACCESS_TOKEN BOARD_ID     (boards:read, pins:write; image required)
  Tumblr    BLOG CONSUMER_KEY CONSUMER_SECRET TOKEN TOKEN_SECRET  (OAuth1)
  VK        ACCESS_TOKEN COMMUNITY_ID (wall and photos rights)
  WordPress SITE USERNAME APP_PASSWORD  (application password; spaces allowed; publishes a post with the chart)
  Matrix    HOMESERVER ACCESS_TOKEN ROOM_ID  (room id like !abc:matrix.org; join the bot first)
  Mattermost SERVER BOT_TOKEN CHANNEL_ID  (26-character channel id)
  Webhook   URL [SECRET]              (multipart: text, caption, source, image; use it for Teams, Google Chat, Zapier, Make, n8n)
Each destination has its own caption language and prompt, and a Test connection button (not for Eitaa). Captions are cut to the platform limit (X: 280, Bluesky: 300, Mastodon: 500).
/pub_test             preview a caption
Then press "Send public" on the chart panel.

If the MT5 Common\Files folder is not the default one, set bridge_root in data/public_poster.json.
