# RikShare – Geo-Spatial Auto-Pooling & Dynamic Fare-Splitting Engine

**RikShare** is a lightweight, two-sided peer-to-peer Auto-Rickshaw Ride-Sharing, Dynamic Fare-Splitting, and Captain Dispatch web application inspired by Rapido Auto. Built as a single-service FastAPI + SQLite + vanilla HTML/CSS/JS application, it runs comfortably under **150 MB RAM** on Render's 512 MB free tier.

## Key Features

- **Single-Service Architecture (< 150 MB RAM):** One FastAPI process serves both REST APIs and static frontend files (`/static/index.html`, `/static/styles.css`, `/static/app.js`).
- **Role-Based Auth & Vehicle Profiles:** SQLite (`rikshare.db`) with salted SHA-256 (`hashlib` + `secrets`) password hashing, Bearer session tokens, Passenger vs. Auto Driver (Captain) registration (including Auto Plate, Model/Fuel Type, License ID, and Seat Capacity), plus a 1-click Demo Auto Driver (Captain) login.
- **Interactive Maps & Routing (Zero API Keys):** Leaflet.js + OpenStreetMap tiles, Nominatim search, quick presets, custom lat/lng entry, and OSRM routing (`router.project-osrm.org`) with pure Python/JS Haversine fallback.
- **Geo-Spatial Route Overlap Engine (Pure Python `math`):**
  - Matches passengers whose pickups are within **800 m** (Haversine distance).
  - Matches drops within **1 km** or along the same directional bearing corridor (`<= 35°`).
- **Yellow-and-Black Auto Verification Card:** Once a captain accepts, passengers immediately see a realistic Indian commercial Number Plate badge (`MH-09 DK 4512`), Auto Model & Capacity, Captain Name, 1-tap Call/Copy Phone, Verified License ID, and Trip Status (`Driver Arriving` -> `Trip Started` -> `Completed`).
- **Captain Dispatch Dashboard:** Online/Offline Duty toggle, live 3-second incoming ride requests feed with route map preview, occupancy badge, total payout, in-ride chat, and `Start Trip` -> `Complete Trip & Collect Fare` lifecycle.
- **Dynamic Proportional Fare Splitter:**
  $$\text{Rider Share} = \text{Total Auto Fare} \times \left(\frac{\text{Rider Distance}}{\sum \text{All Riders' Distances}}\right)$$
  Base ₹25 (first 1.5 km) + ₹15/km thereafter, settling passenger savings and captain earnings atomically in SQLite.

## Project Structure

```text
rikshare/
├── main.py              # FastAPI app, SQLite schema, Auth, Geo-Spatial matching & Driver Dispatch APIs
├── requirements.txt     # Minimal dependencies (fastapi, uvicorn[standard], pydantic)
├── render.yaml          # Render deployment configuration (--workers 1)
├── README.md            # Overview and deployment instructions
└── static/
    ├── index.html       # Semantic HTML (Role Auth, Passenger Map & Verification Card, Captain Dashboard, History Modal)
    ├── styles.css       # Rapido yellow (#FFCA20) & jet-black mobile-first styling + Indian Number Plate badge
    └── app.js           # Role routing, Leaflet map, OSRM routing, Passenger/Captain 3s polling & UI logic
```

## Run Locally

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
```

Open `http://localhost:8000` across separate browser windows/profiles:
- **Window 1:** Create and log in as Passenger 1, pick *FC Road Main Gate* → *Pune Railway Station*, click **Find Auto Share**.
- **Window 2:** Create and log in as Passenger 2, pick *Fergusson College Gate 2* → *Shivajinagar Metro Station*, click **Find Auto Share** → **Accept & Share**.
- **Window 3:** Click **Demo Auto Driver (Captain)** (*Ramesh Pawar · MH-09 DK 4512*) or register a new Captain, click **Accept Ride**, **Start Trip**, and **Complete Trip & Collect Fare**.

## Deploy on Render (512 MB Free Tier)

1. Push this repository to GitHub/GitLab.
2. Create a new **Blueprint** (using `render.yaml`) or **Web Service** on Render:
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1`
3. Single worker (`--workers 1`) keeps RSS memory usage well below 150 MB.
