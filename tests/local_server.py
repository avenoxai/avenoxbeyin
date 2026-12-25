"""http.server's two servers without the name lookup that HTTPServer.server_bind makes at every start.

It asks getfqdn() for the name of 127.0.0.1. On a GitHub macOS runner that answer takes 35 seconds, and
the tests that start a server of their own spent 12 minutes of a run on it."""
import http.server
import socketserver


class HTTPServer(http.server.HTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
