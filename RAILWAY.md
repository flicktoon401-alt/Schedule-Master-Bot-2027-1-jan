# Schedule Master v3.1 ko Railway par kaise chalayein

## GitHub aur Railway

1. Android mein ZIP extract karo. GitHub repository ke top level par `Dockerfile`, `main.py`, `requirements.txt`, `mini.js` aur baaki files rakho. Sirf ZIP upload karne se build nahi hoga. Existing Render service ka automatic deploy avoid karna hai to separate branch ya private repo use karo.
2. Railway dashboard mein **New Project → GitHub Repository** se repo choose karo. **Add Variables** select karo. Existing Supabase project use kar rahe ho to koi SQL run nahi karna hai.
3. Neeche wali values apne existing host se Railway ke private **Variables** mein copy karo. Placeholder ko actual value se replace karo. Keys, token aur .env ko GitHub par upload mat karo.

```dotenv
MASTER_BOT_TOKEN=your_existing_master_bot_token
ADMIN_IDS=your_numeric_telegram_id
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_KEY=your_existing_service_role_key
ENCRYPT_KEY=your_existing_fernet_key
TZ_NAME=Asia/Kolkata
```

Admin ek se zyada hain to IDs comma se separate karo. Existing timezone aur ENCRYPT_KEY same rakho. Agar custom limits ya Premium integration pehle configured thi, unki relevant settings bhi transfer karo. `SUPABASE_URL` database project ka hi URL hai.

4. Service mein **Settings → Networking → Public Networking → Generate Domain** select karo. Automatic port use karo. Railway par purana `BASE_URL`, `RENDER_EXTERNAL_URL` aur manually set kiya hua `PORT` mat copy karo. Code Railway ke `RAILWAY_PUBLIC_DOMAIN` se HTTPS URL banata hai. Agar custom domain hai to `BASE_URL=https://bot.example.com` set kar sakte ho. Explicit BASE_URL ki priority sabse zyada hai.
5. **Replicas** ko 1 par rakho aur **Serverless** off rakho. HTTP healthcheck path `/ready` set karo. Dockerfile dependencies install karke `python main.py` chalata hai. Build aur start command overrides blank rakho. Bot ko cron job ki tarah mat chalao.
6. Migration ke waqt purani service stop ya suspend karo, phir Railway deployment start karo. Same token ke do active pollers conflict kar sakte hain. Supabase aur purana project delete karne ki zaroorat nahi hai. Agar pehle hi deployment start ho chuka tha, public domain aur variables add karne ke baad redeploy karo.

## Verify karo

- Apne generated domain par `/health/version` open karo. Response `scheduler-v3.1` hona chahiye. `/ready` par initialization complete hone ke baad `ready` aayega. Ye check live Telegram delivery confirm nahi karta.
- Master bot mein `/start` aur clone bot ki private chat mein `/schedule` bhejo. Purane messages ke buttons mein old domain rehta hai. Naye buttons se hi Mini App open karo. Active clone webhooks startup par latest URL ke liye check hote hain.
- Saved posts Supabase mein rahengi. In-progress drafts dobara banao. Test post mein real audience ko notification na bhejne ke liye alag test channel aur isolated bot use karo.

## Common issues

| Logs ya problem | Kya check karein |
| --- | --- |
| No public domain | Domain generate karo aur redeploy karo. Agar domain variable missing ho to BASE_URL mein Railway ka poora public HTTPS URL set karo. |
| Missing service variables | Error mein diye gaye variable names ko isi service ke Variables mein add karo. |
| InvalidToken while decrypting | Purana ENCRYPT_KEY restore karo. Nayi key se existing clone tokens nahi khulenge. |
| TelegramConflictError | Same master bot ki doosri deployment band karo. |
| Old Render URL open ho raha hai | Variables se purana BASE_URL hatao. Redeploy ke baad clone chat mein /schedule se naya button lo. |
| Build mein main.py missing | GitHub par Dockerfile aur saare source files ek hi directory mein hone chahiye. Agar repo mein subfolder hai to Railway Root Directory us folder par set karo. |

## Wapas Render par jaane ke liye

Pehle Railway service stop karo. Render par original environment ke saath service start karo. Naye buttons ke liye clone chat mein /schedule bhejo.

[Railway GitHub setup](https://docs.railway.com/quick-start) · [Dockerfile](https://docs.railway.com/builds/dockerfiles) · [Domains](https://docs.railway.com/networking/public-networking) · [Variables](https://docs.railway.com/variables/reference) · [Health checks](https://docs.railway.com/deployments/healthchecks)
