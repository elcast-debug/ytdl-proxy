# SyncVR yt-dlp Relay (Vercel Edition)

Deployable Python Serverless Function for Vercel (`api/index.py` + `requirements.txt` + `vercel.json`).

## Deploy to Vercel via GitHub
1. Push this `Vercel~` folder to a GitHub repository.
2. In the [Vercel Dashboard](https://vercel.com/new), import that GitHub repository and click **Deploy** (zero build configuration needed).
3. *(Recommended for `/live` & `/slot/1..8`)* Add **Upstash Redis** (or Vercel KV) from Vercel Storage/Marketplace so `KV_REST_API_URL` & `KV_REST_API_TOKEN` are set automatically across serverless instances.
4. *(Optional if YouTube flags datacenter IPs)* Export a `cookies.txt`, base64-encode it, and set `YTDLP_COOKIES_B64` in Vercel Environment Variables.
5. In Unity, open **`Tools > SyncVR yt-dlp > Setup Window`**, set **Server Base URL** to `https://your-project.vercel.app`, and click **Apply Base URL to All Scene Players**.
