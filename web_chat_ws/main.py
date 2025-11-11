import gspread
from google.oauth2.service_account import Credentials
from fastapi import FastAPI, Request, Form, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from datetime import datetime
import pytz
import os
from contextlib import asynccontextmanager
from typing import List, Dict
from pywebpush import webpush, WebPushException
import json

# --- Constants ---
VAPID_PRIVATE_KEY = "YM4weelwChhnJm0rX4g0pUyk-MHekM4_Wx6bOkTc_88"
VAPID_PUBLIC_KEY = "BN0tQoXhQWHyMpn7w8P45jGlHkxZ8ajYJIauASrC5PhqHwgGfmMMUj4fuXvYtlI-nLJ-tgzezYVEd-EpMlcg598"
VAPID_EMAIL = "mailto:your_email@example.com" # Replace with your email
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_PATH = os.path.join(BASE_DIR, "gen-lang-client-0094187890-a949d3db2173.json")
SPREADSHEET_ID = '1PnjL6RELJm4dFKefAr0XkDFt3AaTkZpe9zBzC20y00o'
USERS_SHEET_NAME = 'users'
MESSAGES_SHEET_NAME = 'messages'
SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive'
]

# --- Global State ---
spreadsheet = None
# push_subscriptions = [] # No longer used, will be stored in Google Sheets
PUSH_SUBS_SHEET_NAME = 'push_subscriptions'


# --- Connection Manager for WebSockets ---
class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def send_personal_message(self, message: str, websocket: WebSocket):
        await websocket.send_text(message)

    async def broadcast(self, message: str):
        for connection in self.active_connections:
            await connection.send_text(message)

manager = ConnectionManager()

# --- App Lifespan (for startup and shutdown events) ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Initialize the Google Sheets connection once.
    global spreadsheet
    print("Application startup: Initializing Google Sheets connection...")
    try:
        credentials = Credentials.from_service_account_file(CREDENTIALS_PATH, scopes=SCOPES)
        client = gspread.authorize(credentials)
        spreadsheet = client.open_by_key(SPREADSHEET_ID)
        print("Google Sheets connection successful.")
    except FileNotFoundError:
        print(f"FATAL: Credentials file not found at {CREDENTIALS_PATH}")
        spreadsheet = None
    except Exception as e:
        print(f"FATAL: Failed to connect to Google Sheets: {e}")
        spreadsheet = None
    yield
    # Shutdown
    print("Application shutdown.")

# --- FastAPI Setup ---
app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

# --- Helper Functions ---
def get_spreadsheet():
    if spreadsheet is None:
        raise HTTPException(status_code=503, detail="Server is not connected to the data source.")
    return spreadsheet

# --- API Endpoints ---
@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse("index_bundle.html", {"request": request})

@app.post("/login")
async def login(username: str = Form(...)):
    try:
        ss = get_spreadsheet()
        users_sheet = ss.worksheet(USERS_SHEET_NAME)
        all_users_data = users_sheet.get_all_values()
        user_rows = all_users_data[1:] if len(all_users_data) > 1 else []

        for row in user_rows:
            if row and row[0].lower() == username.lower():
                user_role = row[1] if len(row) > 1 else 'user'
                return JSONResponse(content={"username": username, "role": user_role})
        
        raise HTTPException(status_code=401, detail="You are not an authorized user.")
    except gspread.WorksheetNotFound:
        raise HTTPException(status_code=500, detail=f"'{USERS_SHEET_NAME}' sheet not found.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"An error occurred during authentication: {e}")

@app.get("/messages")
async def get_messages():
    try:
        ss = get_spreadsheet()
        messages_sheet = ss.worksheet(MESSAGES_SHEET_NAME)
        all_values = messages_sheet.get_all_values()
        sheet_rows = all_values[1:] if len(all_values) > 1 else []
        
        formatted_messages = []
        for row in sheet_rows:
            if len(row) >= 4:
                date_str, time_str, sender, message = row[:4]
                try:
                    f_date = f"{date_str[:4]}.{date_str[4:6]}.{date_str[6:]}"
                    f_time = f"{time_str[:2]}:{time_str[2:4]}"
                    formatted_messages.append(f"[{f_date} {f_time}] {sender}: {message}")
                except (TypeError, IndexError):
                    formatted_messages.append(f"[Invalid Timestamp] {sender}: {message}")
        return JSONResponse(content=formatted_messages)
    except gspread.WorksheetNotFound:
        try:
            ss = get_spreadsheet()
            messages_sheet = ss.add_worksheet(title=MESSAGES_SHEET_NAME, rows=1000, cols=10)
            messages_sheet.append_row(['Date', 'Time', 'Sender', 'Message'])
            return JSONResponse(content=[])
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to create messages sheet: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch messages: {e}")

async def _process_and_broadcast_message(username: str, message: str):
    if not username or not message:
        raise HTTPException(status_code=400, detail="Username and message are required.")
    try:
        ss = get_spreadsheet()
        messages_sheet = ss.worksheet(MESSAGES_SHEET_NAME)
        
        kst = pytz.timezone('Asia/Seoul')
        now = datetime.now(kst)
        date_str = now.strftime("%Y%m%d")
        time_str = now.strftime("%H%M%S")
        
        # Append to Google Sheet
        messages_sheet.append_row([date_str, time_str, username, message])
        
        # Format message for broadcasting
        formatted_message = f"[{date_str[:4]}.{date_str[4:6]}.{date_str[6:]} {time_str[:2]}:{time_str[2:4]}] {username}: {message}"
        
        # Broadcast to all connected WebSockets
        await manager.broadcast(formatted_message)

        # Send web push notifications
        try:
            ss = get_spreadsheet()
            subs_sheet = ss.worksheet(PUSH_SUBS_SHEET_NAME)
            all_subscriptions = subs_sheet.get_all_records()
        except (gspread.WorksheetNotFound, gspread.exceptions.GSpreadException) as e:
            print(f"Could not retrieve push subscriptions: {e}")
            all_subscriptions = [] # Continue without sending pushes

        inactive_endpoints = []
        for sub_record in all_subscriptions:
            subscription_info = {
                "endpoint": sub_record.get('endpoint'),
                "keys": {
                    "p256dh": sub_record.get('p256dh'),
                    "auth": sub_record.get('auth')
                }
            }
            try:
                webpush(
                    subscription_info=subscription_info,
                    data=json.dumps({"title": "New Message", "body": formatted_message}),
                    vapid_private_key=VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": VAPID_EMAIL}
                )
            except WebPushException as ex:
                print(f"Web push failed for {subscription_info['endpoint']}: {ex}")
                if ex.response and ex.response.status_code in [404, 410]:
                    inactive_endpoints.append(subscription_info['endpoint'])
        
        # Remove inactive subscriptions from the sheet
        if inactive_endpoints:
            for endpoint in inactive_endpoints:
                try:
                    cell = subs_sheet.find(endpoint)
                    if cell:
                        subs_sheet.delete_rows(cell.row)
                        print(f"Removed inactive subscription: {endpoint}")
                except Exception as e:
                    print(f"Error removing inactive subscription {endpoint}: {e}")

        
        return {"status": "success"}
    except gspread.WorksheetNotFound:
        raise HTTPException(status_code=500, detail=f"'{MESSAGES_SHEET_NAME}' sheet not found.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to process and broadcast message: {e}")

@app.post("/subscribe")
async def subscribe(subscription: Dict):
    """
    Subscribes a client to push notifications by saving the subscription to Google Sheets.
    """
    try:
        ss = get_spreadsheet()
        try:
            sheet = ss.worksheet(PUSH_SUBS_SHEET_NAME)
        except gspread.WorksheetNotFound:
            # Create sheet if it doesn't exist
            sheet = ss.add_worksheet(title=PUSH_SUBS_SHEET_NAME, rows=100, cols=3)
            sheet.append_row(['endpoint', 'p256dh', 'auth']) # Header

        # Check if endpoint already exists
        all_subscriptions = sheet.get_all_records()
        endpoint = subscription.get('endpoint')
        if any(sub['endpoint'] == endpoint for sub in all_subscriptions):
            print(f"Subscription for endpoint {endpoint} already exists.")
            return {"status": "already_subscribed"}

        # Append new subscription
        p256dh = subscription.get('keys', {}).get('p256dh')
        auth = subscription.get('keys', {}).get('auth')
        sheet.append_row([endpoint, p256dh, auth])
        print(f"New subscription added: {endpoint}")

        return {"status": "success"}
    except Exception as e:
        print(f"Error in /subscribe: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/unsubscribe")
async def unsubscribe(subscription: Dict):
    """
    Unsubscribes a client by removing the subscription from Google Sheets.
    """
    try:
        ss = get_spreadsheet()
        sheet = ss.worksheet(PUSH_SUBS_SHEET_NAME)
        
        endpoint_to_remove = subscription.get("endpoint")
        if not endpoint_to_remove:
            raise HTTPException(status_code=400, detail="Endpoint not provided.")

        cell = sheet.find(endpoint_to_remove)
        if cell:
            sheet.delete_rows(cell.row)
            print(f"Removed subscription with endpoint: {endpoint_to_remove}")
            return {"status": "success"}
        else:
            print(f"Subscription with endpoint not found: {endpoint_to_remove}")
            raise HTTPException(status_code=404, detail="Subscription not found.")
            
    except gspread.WorksheetNotFound:
        raise HTTPException(status_code=404, detail=f"'{PUSH_SUBS_SHEET_NAME}' sheet not found.")
    except Exception as e:
        print(f"Error in /unsubscribe: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# This endpoint will now be used to *persist* messages to Google Sheets
# and then broadcast them via WebSockets.
@app.post("/messages")
async def send_message(username: str = Form(...), message: str = Form(...)):
    await _process_and_broadcast_message(username, message)
    return JSONResponse(content={"status": "success"})

@app.post("/admin/reset_messages")
async def reset_messages(request: Request):
    # In a real application, you would add authentication/authorization here
    # to ensure only admin users can access this endpoint.
    # For now, we'll assume the frontend handles the admin check for button visibility.
    try:
        ss = get_spreadsheet()
        messages_sheet = ss.worksheet(MESSAGES_SHEET_NAME)
        
        total_rows = messages_sheet.row_count
        if total_rows > 1:
            messages_sheet.delete_rows(2, total_rows)
        
        await manager.broadcast("Chat has been reset by an admin.")
        return JSONResponse(content={"status": "success", "message": "All messages deleted."})
    except gspread.WorksheetNotFound:
        raise HTTPException(status_code=500, detail=f"'{MESSAGES_SHEET_NAME}' sheet not found.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"An error occurred during message reset: {e}")

# WebSocket endpoint for real-time communication
@app.websocket("/ws/{username}")
async def websocket_endpoint(websocket: WebSocket, username: str):
    await manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            print(f"Received WebSocket message from {username}: {data}")
            await _process_and_broadcast_message(username, data)
    except WebSocketDisconnect:
        manager.disconnect(websocket)
        await manager.broadcast(f"User {username} left the chat.")
    except Exception as e:
        print(f"WebSocket error for {username}: {e}")
        manager.disconnect(websocket)
        await manager.broadcast(f"User {username} disconnected due to an error.")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)