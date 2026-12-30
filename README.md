# Schedule Master · v3.1

**Railway par deployment ke liye [RAILWAY.md](RAILWAY.md) follow karo.** Railway par public domain generate karne ke baad BASE_URL aur PORT automatically resolve hote hain. Purana Render BASE_URL copy mat karna.

## Render par existing bot ko update karna

1. Apna current source aur hosting settings ka backup rakho. Existing Supabase database ke liye **koi SQL mat chalao**. Purane project ka reset script data delete kar sakta hai.
2. ZIP extract karo. Jis folder mein abhi `main.py` hai, usmein extracted files copy karo. Dono HTML files aur nayi `mini.js` file bhi upload karo. GitHub se deploy karte ho to updated files commit karke apni connected branch ko redeploy karo.
3. Existing `MASTER_BOT_TOKEN`, `ADMIN_IDS`, `SUPABASE_URL`, `SUPABASE_KEY`, `ENCRYPT_KEY` aur `TZ_NAME` same rakho. Purani encryption key ke bina saved bot tokens nahi khulenge. `BASE_URL` isi Python service ka public HTTPS root hona chahiye, jaise `https://example.onrender.com`. Iske end mein `/schedule` mat lagao. Render par BASE_URL absent ho to code RENDER_EXTERNAL_URL use karta hai.
4. Python 3.12 par test hua hai. Build command `pip install -r requirements.txt` aur start command `python main.py` rakho. Ek hi instance chalao. Existing clone bots dobara banane ki zaroorat nahi hai.
5. Deploy ke baad `/health` par `ok` aur `/health/version` par `scheduler-v3.1` check karo. Purani Mini App close karo. Clone bot ki private chat mein `/schedule` bhejo. Naye menu mein **View in chat** dikhna chahiye. Agar purana error hi dikh raha hai, BASE_URL, deployment branch aur latest build check karo.
6. Doosre Telegram account par private test channel se verify karo. Isi bot aur us user ko posting rights chahiye. Post sab connected targets par jaati hai, isliye test ke liye alag test bot ya isolated account use karo.

## Phone par schedule kaise karein

- **New Post → Preview → Set Date & Time** se calendar ya **Schedule in chat** choose karo. Chat mein 24-hour time `DD-MM-YYYY HH:MM` format mein bhejo. Chat shortcuts +10 min, +30 min aur +1 hr directly save karte hain. Calendar ke shortcuts preview set karte hain. Save ke liye Schedule dabao.
- **Repeat → Type interval in chat** se `30m`, `6h`, `2d` ya `1w` bhej sakte ho. Repeat aur schedule dono ke liye Back available hai.
- **View in chat** se pending posts dekho, edit karo ya cancel karo. **Pending Posts** Mini App mein live timer, refresh aur multi-select delete milta hai.
- Agar Mini App slow ho to **Try again** dabao. Session missing ho to **Back to chat** ya × se close karke chat option chuno. Sirf browser mein link paste karne se private data nahi khulega. Confirmation missing ho to dobara schedule karne se pehle pending list check karo.
- Telegram signed session verify hota hai. Owner aur har member ki list alag hai. App current bot token se member ka session check karta hai aur Telegram script delay ya block ho to available signed launch data use karta hai.

## Upgrade behaviour

- Saved schedules Supabase mein rehte hain. Server restart ke baad member ko message bheje bina bhi uski pending post ke liye parent bot resolve hota hai. Unfinished drafts, Mini App draft links aur chat steps RAM mein hain. Restart ke baad unfinished draft dobara banao. Draft links maximum 24 hours tak valid hain. New Post, Back aur Cancel purane picker ko close karte hain.
- Ek hi draft par simultaneous taps mein sirf ek save claim hota hai. Bot alag users ke due posts ko limited parallel batches mein process karta hai. Ek user ke posts order mein process hote hain. Sleeping host par delivery late ho sakti hai. Large deployment capacity aur live Telegram delivery ka load test nahi hua hai.
- Naye manual channel connection ke liye bot aur user dono ko posting rights chahiye. Unknown admin ka channel ab clone owner ko automatically assign nahi hota. Purane targets ko Target Channel menu mein review karo. My Bots mein sirf apne banaye bots dikhte hain.
- Bot chat mein naya personal Telegram OTP ya 2FA login disabled hai. Existing per-user Premium sessions ke liye /premium se status aur removal available hai. Global PREMIUM_SESSION sirf ADMIN_IDS ke accounts ke liye fallback hai. Regular scheduling ko personal Telegram login ki zaroorat nahi hai.

## Fresh installation only

Railway par automatic domain ke liye neeche ka BASE_URL example skip karo.

Empty Supabase project mein `complete_schema.sql` ek baar chalao. Existing deployment par skip karo. Apne host ke private environment settings mein values set karo. Keys GitHub par upload mat karna.

```dotenv
MASTER_BOT_TOKEN=replace_me
ADMIN_IDS=123456789
SUPABASE_URL=https://example.supabase.co
SUPABASE_KEY=replace_with_service_role_key
ENCRYPT_KEY=replace_with_fernet_key
BASE_URL=https://example.onrender.com
TZ_NAME=Asia/Kolkata
MAX_BOTS_PER_USER=3
MAX_TARGETS_PER_BOT=10
```

Fresh install ke liye key generate karne ka command `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` hai. Existing bot ki key mat badlo.

## Local checks

Run from the project root after installing requirements.

```bash
python -m unittest discover -s tests -v
```

The optional mobile checks need Playwright and Chromium. Install Playwright separately, then run `PYTHONPATH=. python tests/mobile_check.py`. Set CHROMIUM_PATH if Chromium is outside PATH. These checks use synthetic sessions, a local HTTP server, and mocked Telegram and Supabase calls. They never publish a post.
