#!/usr/bin/env python3
"""
Simple HTTP server that accepts POSTed JSON and a tkinter GUI that displays received JSON.

Usage:
  python TestServer.py [--port PORT]

Send JSON with PowerShell:
  $json = '{"hello": "world"}'; Invoke-RestMethod -Uri http://localhost:8000/ -Method Post -Body $json -ContentType 'application/json'

Notes:
 - The HTTP server runs in a background thread. tkinter runs in the main thread (required on Windows).
 - Received JSON messages are queued and polled by the GUI.
"""

import argparse
import datetime
import json
import queue
import threading
import tkinter as tk
from tkinter import scrolledtext
from tkinter import ttk
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from typing import Any, Optional
import socket
import urllib.request
import urllib.error


# Shared queue for messages from HTTP handler to GUI
MSG_QUEUE: "queue.Queue[str]" = queue.Queue()


class JSONRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length > 0 else b""
        client_ip = self.client_address[0]

        try:
            text = body.decode("utf-8")
            data: Any = json.loads(text)
            pretty = json.dumps(data, ensure_ascii=False, indent=2)
            entry = f"{datetime.datetime.now().isoformat()} - {client_ip}:\n{pretty}\n\n"
        except Exception as e:
            entry = (
                f"{datetime.datetime.now().isoformat()} - ERROR parsing JSON from {client_ip}: {e}\n"
                f"Raw: {body!r}\n\n"
            )

        # Put the entry into the GUI queue
        MSG_QUEUE.put(entry)

        # Respond OK
        response = b"OK"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, format: str, *args: object) -> None:  # pragma: no cover - small helper
        # Keep logging minimal to avoid cluttering stderr; could be extended to use logging module.
        super().log_message(format, *args)


def run_server(port: int) -> None:
    server = ThreadingHTTPServer(("", port), JSONRequestHandler)
    print(f"HTTP server listening on http://localhost:{port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def get_local_ips() -> list[str]:
    """Return a sorted list of local IPv4 addresses (non-loopback)."""
    ips: set[str] = set()
    # Try hostname resolution
    try:
        hostname = socket.gethostname()
        for res in socket.getaddrinfo(hostname, None):
            af, _socktype, _proto, _canonname, sa = res
            if af == socket.AF_INET:
                ip = sa[0]
                if not ip.startswith("127."):
                    ips.add(ip)
    except Exception:
        pass

    # UDP trick to get the primary outbound IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # doesn't actually send data
        s.connect(("8.8.8.8", 80))
        primary = s.getsockname()[0]
        s.close()
        if primary and not primary.startswith("127."):
            ips.add(primary)
    except Exception:
        pass

    return sorted(ips)


def get_public_ip(timeout: int = 5) -> Optional[str]:
    """Query an external service to obtain the public IP. Returns None on failure."""
    try:
        with urllib.request.urlopen("https://api.ipify.org?format=text", timeout=timeout) as resp:
            return resp.read().decode().strip()
    except urllib.error.URLError:
        return None
    except Exception:
        return None


class JSONViewerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("JSON Receiver")
        self._build_ui()
        # periodically poll the message queue
        self._poll_queue()

    def _build_ui(self) -> None:
        # Treeview for JSON display
        tree_frame = tk.Frame(self.root)
        tree_frame.pack(fill=tk.BOTH, expand=True)

        self.tree = ttk.Treeview(tree_frame)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        hsb = ttk.Scrollbar(self.root, orient="horizontal", command=self.tree.xview)
        hsb.pack(fill=tk.X)

        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        # columns: show key and value
        self.tree["columns"] = ("value",)
        self.tree.heading("#0", text="Key")
        self.tree.heading("value", text="Value")
        self.tree.column("value", width=400)

        btn_frame = tk.Frame(self.root)
        btn_frame.pack(fill=tk.X)

        clear_btn = tk.Button(btn_frame, text="Clear", command=self._clear)
        clear_btn.pack(side=tk.LEFT, padx=4, pady=4)

        quit_btn = tk.Button(btn_frame, text="Quit", command=self.root.quit)
        quit_btn.pack(side=tk.RIGHT, padx=4, pady=4)

    def _clear(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)

    def _insert_json(self, parent: str, key: str, value: Any) -> None:
        """Recursively insert JSON into the treeview."""
        # represent primitives as leaves
        if isinstance(value, dict):
            node_id = self.tree.insert(parent, tk.END, text=key, values=("{object}",))
            for k, v in value.items():
                self._insert_json(node_id, k, v)
        elif isinstance(value, list):
            node_id = self.tree.insert(parent, tk.END, text=key, values=(f"[list] ({len(value)})",))
            for idx, item in enumerate(value):
                self._insert_json(node_id, f"[{idx}]", item)
        else:
            # leaf
            display = str(value)
            self.tree.insert(parent, tk.END, text=key, values=(display,))

    def _poll_queue(self) -> None:
        try:
            while True:
                msg = MSG_QUEUE.get_nowait()
                # msg contains timestamp, client_ip and pretty JSON text
                # Try to extract JSON part: split on first newline after the header
                try:
                    # header line ends with ':' and next line begins JSON
                    header_end = msg.index('\n')
                    body = msg[header_end+1:]
                    data = json.loads(body)
                    root_id = self.tree.insert("", tk.END, text=f"{datetime.datetime.now().isoformat()}")
                    # if top-level is not an object with a single name, use index
                    if isinstance(data, dict):
                        for k, v in data.items():
                            self._insert_json(root_id, k, v)
                    else:
                        # top-level array or primitive
                        self._insert_json(root_id, "value", data)
                except Exception:
                    # On any parse error, just insert raw text
                    nid = self.tree.insert("", tk.END, text=f"{datetime.datetime.now().isoformat()} - RAW")
                    self.tree.insert(nid, tk.END, text=msg, values=("",))
                self.tree.see(self.tree.get_children()[-1])
        except queue.Empty:
            pass
        # poll again after 200 ms
        self.root.after(200, self._poll_queue)


def main() -> None:
    parser = argparse.ArgumentParser(description="Simple JSON POST receiver with tkinter display")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default 8000)")
    args = parser.parse_args()
    # Print local and public IPs on startup
    try:
        local_ips = get_local_ips()
        if local_ips:
            print("Local IPv4 addresses:")
            for ip in local_ips:
                print(f" - {ip}")
        else:
            print("Local IPv4 addresses: none found")

        public_ip = get_public_ip()
        if public_ip:
            print(f"Public IP: {public_ip}")
        else:
            print("Public IP: could not be determined")
    except Exception:
        # Do not fail startup for IP lookup issues
        print("IP lookup failed")

    # Start HTTP server in background thread
    server_thread = threading.Thread(target=run_server, args=(args.port,), daemon=True)
    server_thread.start()

    # Start tkinter GUI in main thread
    root = tk.Tk()
    app = JSONViewerApp(root)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
