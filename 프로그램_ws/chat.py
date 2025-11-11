# chat.py
import tkinter as tk
from tkinter import ttk, simpledialog, messagebox
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime
import os
import time
import threading
import queue
import sqlite3
import websocket
import json

# --- Constants ---
# Make paths absolute based on the script's location
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_PATH = os.path.join(BASE_DIR, "gen-lang-client-0094187890-a949d3db2173.json")
CHAT_CACHE_DB = os.path.join(BASE_DIR, 'chat_cache.db')

SPREADSHEET_ID = '1PnjL6RELJm4dFKefAr0XkDFt3AaTkZpe9zBzC20y00o'
USERS_SHEET_NAME = 'users'
MESSAGES_SHEET_NAME = 'messages' # Reverted to single messages sheet
SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive'
]

class ChatApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Hybrid Chat")
        self.geometry("600x700")

        # General Setup
        self.db_conn = self.init_db()
        self.credentials = self.load_credentials()
        self.message_queue = queue.Queue()
        self.username = None
        self.user_role = None

        # Polling Setup
        self.polling_thread = None
        self.stop_polling_event = threading.Event()
        self.sync_lock = threading.Lock()

        # Mode selection
        self.mode = tk.StringVar(value="WebSocket")

        # WebSocket Setup
        self.ws_app = None
        self.websocket_thread = None
        self.stop_websocket_event = threading.Event()

        if not self.credentials or not self.db_conn:
            self.destroy()
            return

        self.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.after(100, self.process_queue)
        self.start_session()

    def start_session(self):
        auth_info = self.authenticate_user()
        if not auth_info:
            self.destroy()
            return

        self.username, self.user_role = auth_info
        self.title(f"Hybrid Chat - {self.username}")
            
        self._build_ui()
        self.load_initial_messages() # This will perform one initial sync
        
        # Set the default mode and start the corresponding threads
        self._on_mode_change()

    def init_db(self):
        try:
            conn = sqlite3.connect(CHAT_CACHE_DB, check_same_thread=False)
            cursor = conn.cursor()
            # Reverted DB schema (no channel column)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT,
                time TEXT,
                sender TEXT,
                message TEXT,
                UNIQUE(date, time, sender, message)
            )
            """)
            conn.commit()
            return conn
        except sqlite3.Error as e:
            messagebox.showerror("Database Error", f"Failed to initialize database: {e}")
            return None

    def load_credentials(self):
        if not os.path.exists(CREDENTIALS_PATH):
            messagebox.showerror("Error", f"Credentials file not found at: {os.path.abspath(CREDENTIALS_PATH)}")
            return None
        try:
            return Credentials.from_service_account_file(CREDENTIALS_PATH, scopes=SCOPES)
        except Exception as e:
            messagebox.showerror("Credentials Error", f"Failed to load credentials: {e}")
            return None

    def authenticate_user(self):
        while True:
            username = simpledialog.askstring("Username", "Enter your username:", parent=self)
            if not username:
                return None  # User cancelled
            try:
                client = gspread.authorize(self.credentials)
                spreadsheet = client.open_by_key(SPREADSHEET_ID)
                
                try:
                    users_sheet = spreadsheet.worksheet(USERS_SHEET_NAME)
                except gspread.WorksheetNotFound:
                    messagebox.showerror("Error", f"'{USERS_SHEET_NAME}' sheet not found.")
                    return None

                all_users_data = users_sheet.get_all_values()
                user_rows = all_users_data[1:] if len(all_users_data) > 1 else []

                for row in user_rows:
                    if row and row[0] == username:
                        user_role = row[1] if len(row) > 1 else 'user'
                        return username, user_role # Success
                
                messagebox.showwarning("Authentication Failed", "You are not an authorized user. Please try again.")

            except Exception as e:
                messagebox.showerror("Authentication Error", f"An error occurred during authentication: {e}")
                return None

    def _build_ui(self):
        self.chat_frame = ttk.Frame(self, padding="10")
        self.chat_frame.pack(fill="both", expand=True)

        mode_frame = ttk.LabelFrame(self.chat_frame, text="Mode")
        mode_frame.pack(fill='x', pady=5)

        ttk.Radiobutton(mode_frame, text="WebSocket", variable=self.mode, value="WebSocket", command=self._on_mode_change).pack(side="left", padx=5)
        ttk.Radiobutton(mode_frame, text="Polling", variable=self.mode, value="Polling", command=self._on_mode_change).pack(side="left", padx=5)
        ttk.Radiobutton(mode_frame, text="Both", variable=self.mode, value="Both", command=self._on_mode_change).pack(side="left", padx=5)

        top_frame = ttk.Frame(self.chat_frame)
        top_frame.pack(fill='x', pady=(0, 5))

        if self.user_role == 'admin':
            self.reset_button = ttk.Button(top_frame, text="Reset", command=self.reset_chat)
            self.reset_button.pack(side="left", padx=(0, 5))

        self.logout_button = ttk.Button(top_frame, text="Logout", command=self.logout)
        self.logout_button.pack(side="right")

        self.chat_display = tk.Text(self.chat_frame, state='disabled', wrap='word', font=("Arial", 10))
        self.chat_display.pack(fill="both", expand=True, pady=(0, 10))

        input_frame = ttk.Frame(self.chat_frame)
        input_frame.pack(fill="x")

        username_label = ttk.Label(input_frame, text=f"{self.username}:")
        username_label.pack(side="left", padx=(0, 5))

        self.message_entry = ttk.Entry(input_frame, font=("Arial", 10))
        self.message_entry.pack(fill="x", expand=True, side="left", padx=(0, 10))
        self.message_entry.bind("<Return>", self.send_message)

        self.send_button = ttk.Button(input_frame, text="Send", command=self.send_message)
        self.send_button.pack(side="right")

    def _on_mode_change(self):
        mode = self.mode.get()
        self.message_queue.put(f"SYSTEM: Mode changed to {mode}")

        # Stop everything first
        self.stop_polling_event.set()
        self.stop_websocket_event.set()
        if self.ws_app:
            self.ws_app.close()

        # Give threads a moment to stop
        if self.polling_thread and self.polling_thread.is_alive():
            self.polling_thread.join(timeout=0.1)
        if self.websocket_thread and self.websocket_thread.is_alive():
            self.websocket_thread.join(timeout=0.1)

        # Start the selected mode(s)
        if mode in ["Polling", "Both"]:
            self.stop_polling_event.clear()
            self.polling_thread = threading.Thread(target=self.poll_messages, daemon=True)
            self.polling_thread.start()
            self.message_queue.put("SYSTEM: Polling thread started.")

        if mode in ["WebSocket", "Both"]:
            self.stop_websocket_event.clear()
            self.websocket_thread = threading.Thread(target=self._start_websocket, daemon=True)
            self.websocket_thread.start()
            self.message_queue.put("SYSTEM: WebSocket thread started.")

    def logout(self):
        if not messagebox.askokcancel("Logout", "Are you sure you want to log out?"):
            return
        
        self.stop_polling_event.set()
        self.stop_websocket_event.set()
        if self.ws_app:
            self.ws_app.close()

        if self.polling_thread and self.polling_thread.is_alive():
            self.polling_thread.join(timeout=0.1)
        if self.websocket_thread and self.websocket_thread.is_alive():
            self.websocket_thread.join(timeout=0.1)

        self.chat_frame.destroy()
        self.start_session()

    def reset_chat(self):
        if not messagebox.askyesno("Confirm Reset", "Are you sure you want to delete all messages?\nThis cannot be undone."):
            return
        
        self.reset_button.config(state="disabled")
        reset_thread = threading.Thread(target=self._execute_reset, daemon=True)
        reset_thread.start()

    def _execute_reset(self):
        try:
            client = gspread.authorize(self.credentials)
            spreadsheet = client.open_by_key(SPREADSHEET_ID)
            messages_sheet = spreadsheet.worksheet(MESSAGES_SHEET_NAME)
            
            total_rows = messages_sheet.row_count
            if total_rows > 1:
                messages_sheet.delete_rows(2, total_rows)
            
            self.after(0, lambda: messagebox.showinfo("Success", "All messages have been deleted."))
            self.manual_refresh()

        except Exception as e:
            self.after(0, lambda: messagebox.showerror("Reset Failed", f"An error occurred: {e}"))
        finally:
            if self.user_role == 'admin':
                self.after(0, lambda: self.reset_button.config(state="normal"))

    def load_initial_messages(self):
        # Perform the initial sync in a background thread
        initial_sync_thread = threading.Thread(target=self._sync_data, daemon=True)
        initial_sync_thread.start()

    def send_message(self, event=None):
        message = self.message_entry.get()
        if not message:
            return
        
        self.send_button.config(state="disabled")
        
        mode = self.mode.get()
        
        # In WebSocket or Both mode, we send to the server, which handles persistence and broadcast.
        if mode in ["WebSocket", "Both"]:
            if self.ws_app and self.ws_app.sock and self.ws_app.sock.connected:
                # ws_app.send is thread-safe
                threading.Thread(target=self.ws_app.send, args=(message,), daemon=True).start()
                self.message_entry.delete(0, 'end')
                self.send_button.config(state="normal")
            else:
                self.message_queue.put("SYSTEM: WebSocket not connected. Cannot send message.")
                self.send_button.config(state="normal")
        
        # In Polling mode, we write directly to the sheet.
        elif mode == "Polling":
            send_thread = threading.Thread(target=self._execute_send_polling, args=(message,), daemon=True)
            send_thread.start()

    def _execute_send_polling(self, message):
        try:
            client = gspread.authorize(self.credentials)
            spreadsheet = client.open_by_key(SPREADSHEET_ID)
            messages_sheet = spreadsheet.worksheet(MESSAGES_SHEET_NAME)

            now = datetime.now()
            date_str = now.strftime("%Y%m%d")
            time_str = now.strftime("%H%M%S")
            
            messages_sheet.append_row([date_str, time_str, self.username, message])
            self.after(0, lambda: self.message_entry.delete(0, 'end'))
            # The next poll will pick up the sent message.
        except Exception as e:
            messagebox.showerror("Send Error", f"Failed to send message: {e}")
        finally:
            self.after(0, lambda: self.send_button.config(state="normal"))

    def process_queue(self):
        if self.stop_polling_event.is_set():
            return
        try:
            message = self.message_queue.get_nowait()
            self.update_chat_display(message)
        except queue.Empty:
            pass
        finally:
            self.after(200, self.process_queue)

    def update_chat_display(self, message):
        if not self.chat_frame.winfo_exists():
            return
        self.chat_display.config(state='normal')
        self.chat_display.delete('1.0', 'end')
        self.chat_display.insert('1.0', message)
        self.chat_display.config(state='disabled')
        self.chat_display.see('end')
            
    def on_ws_close(self, ws, close_status_code, close_msg):
        if not self.stop_websocket_event.is_set():
            self.message_queue.put("SYSTEM: WebSocket disconnected. Reconnecting...")
            time.sleep(5)
            self._start_websocket() # Simple reconnect logic
        else:
            self.message_queue.put("SYSTEM: WebSocket connection closed.")

    def poll_messages(self):
        while not self.stop_polling_event.is_set():
            time.sleep(5)
            self._sync_data()

    def _format_display_text(self, rows):
        def format_row(row):
            date_str, time_str, sender, message = row[:4]
            try:
                f_date = f"{date_str[:4]}.{date_str[4:6]}.{date_str[6:]}"
                f_time = f"{time_str[:2]}:{time_str[2:4]}"
                return f"[{f_date} {f_time}] {sender}: {message}"
            except (TypeError, IndexError):
                return f"[Invalid Timestamp] {sender}: {message}"
        return "\n".join(map(format_row, rows))

    def _sync_data(self):
        with self.sync_lock:
            if self.stop_polling_event.is_set():
                return
            try:
                client = gspread.authorize(self.credentials)
                spreadsheet = client.open_by_key(SPREADSHEET_ID)
                try:
                    messages_sheet = spreadsheet.worksheet(MESSAGES_SHEET_NAME)
                except gspread.WorksheetNotFound:
                    messages_sheet = spreadsheet.add_worksheet(title=MESSAGES_SHEET_NAME, rows=1000, cols=10)
                    messages_sheet.append_row([f'Comment row for {MESSAGES_SHEET_NAME}'])

                all_values = messages_sheet.get_all_values()
                sheet_rows = all_values[1:] if len(all_values) > 1 else []

                padded_rows = []
                for row in sheet_rows:
                    row_copy = list(row)
                    while len(row_copy) < 4:
                        row_copy.append('')
                    padded_rows.append(tuple(row_copy[:4]))
                sheet_tuples = padded_rows

                # Always sync sheet data to local DB
                cursor = self.db_conn.cursor()
                cursor.execute("DELETE FROM messages")
                cursor.executemany("INSERT INTO messages (date, time, sender, message) VALUES (?, ?, ?, ?)", sheet_tuples)
                self.db_conn.commit()

                # Always queue a GUI update
                display_text = self._format_display_text(sheet_tuples)
                self.message_queue.put(display_text)

            except Exception as e:
                print(f"Sync error: {e}")

    def on_closing(self):
        if messagebox.askokcancel("Quit", "Do you want to quit?"):
            self.stop_polling_event.set()
            if self.polling_thread:
                self.polling_thread.join(timeout=1.0)
            if self.db_conn:
                self.db_conn.close()
            self.destroy()

if __name__ == "__main__":
    app = ChatApp()
    try:
        if app.winfo_exists():
            app.mainloop()
    except tk.TclError:
        pass
