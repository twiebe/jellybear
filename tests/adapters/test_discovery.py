import json
import socket

from jellybear.adapters.jellyfin import discovery


class FakeSocket:
    """Answers the broadcast with ``replies``; then the receive times out."""

    def __init__(self, replies, send_error=None):
        self.replies = list(replies)
        self.sent = []
        self.options = []
        self.timeouts = []
        self.closed = False
        self.send_error = send_error

    def setsockopt(self, level, name, value):
        self.options.append((level, name, value))

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def sendto(self, data, address):
        if self.send_error:
            raise self.send_error
        self.sent.append((data, address))

    def recvfrom(self, size):
        if not self.replies:
            raise socket.timeout("timed out")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply, ("192.168.1.5", 7359)

    def close(self):
        self.closed = True


def answer(**fields):
    return json.dumps(fields).encode("utf-8")


def test_broadcasts_and_collects_answers():
    sock = FakeSocket([answer(Id="a1", Name="Wohnzimmer", Address="http://192.168.1.5:8096"),
                       answer(Id="b2", Name="Büro", Address="https://10.0.0.2:8920")])

    found = discovery.find(2.0, make_socket=lambda: sock)

    assert found == [("a1", "Wohnzimmer", "http://192.168.1.5:8096"),
                     ("b2", "Büro", "https://10.0.0.2:8920")]
    assert sock.sent == [(b"who is JellyfinServer?", ("255.255.255.255", 7359))]
    assert (socket.SOL_SOCKET, socket.SO_BROADCAST, 1) in sock.options
    assert sock.closed


def test_garbage_and_duplicates_are_ignored():
    sock = FakeSocket([b"\xff\xfe not json", b"[1, 2]", answer(Name="no id"),
                       answer(Id="a1", Name="Wohnzimmer", Address="ftp://x"),
                       answer(Id="a1", Name="Wohnzimmer", Address="http://h:8096"),
                       answer(Id="a1", Name="Wohnzimmer", Address="http://h:8096"),
                       answer(Id=5, Name=None, Address="http://n:8096"),
                       OSError("connection refused"),
                       answer(Id="c3", Name="", Address="http://late:8096")])

    found = discovery.find(2.0, make_socket=lambda: sock)

    assert found == [("a1", "Wohnzimmer", "http://h:8096"), ("c3", "", "http://late:8096")]


def test_stops_at_the_timeout():
    clock = [0.0]
    sock = FakeSocket([answer(Id="a%d" % i, Name="S", Address="http://h%d:8096" % i)
                       for i in range(100)])
    real_recv = sock.recvfrom

    def slow_recv(size):
        clock[0] += 0.5
        return real_recv(size)

    sock.recvfrom = slow_recv
    found = discovery.find(2.0, make_socket=lambda: sock, now=lambda: clock[0])

    assert len(found) == 4
    assert all(0 < t <= 2.0 for t in sock.timeouts)


def test_no_network_finds_nothing():
    sock = FakeSocket([], send_error=OSError("network unreachable"))
    assert discovery.find(make_socket=lambda: sock) == []
    assert sock.closed

    def no_socket():
        raise OSError("no sockets")
    assert discovery.find(make_socket=no_socket) == []


def test_a_broken_socket_ends_the_search():
    sock = FakeSocket([answer(Id="a1", Name="S", Address="http://h:8096")] +
                      [OSError("broken")] * 1000)
    found = discovery.find(2.0, make_socket=lambda: sock, now=lambda: 0.0)   # time stands
    assert found == [("a1", "S", "http://h:8096")]
    assert len(sock.replies) == 1000 - discovery.MAX_ERRORS
