# -*- coding: utf-8 -*-

"""
Tests for the PushMultipartParser all other parsers are based on.
"""

import asyncio
from collections import deque
from contextlib import contextmanager
import functools
import unittest

from base64 import b64decode
import multipart


def assertRaiseStrict(text):
    """Runs a test case twice, passing a strict parameter as true or false
    and assumes that the strict test raises an exception."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(self: PushTestBase):
            with self.subTest(strict=False):
                self.reset(strict=False)
                func(self, strict=False)
            with self.subTest(strict=True):
                self.reset(strict=True)
                with self.assertRaisesRegex(multipart.StrictParserError, text):
                    func(self, strict=True)

        return wrapper

    return decorator


class PushTestBase(unittest.TestCase):
    def setUp(self):
        self._parser = None
        self.reset()
        self.events = []

    @contextmanager
    def assertParseError(
        self, errortext, klass: type[Exception] = multipart.MultipartError
    ):
        with self.assertRaises(klass) as r:
            yield
        self.assertIn(errortext, repr(r.exception))

    def reset(self, **ka):
        ka.setdefault("boundary", "boundary")
        self._parser = multipart.PushMultipartParser(**ka)
        self.events = []
        return self

    @property
    def parser(self):
        assert self._parser, "Parser not prepared yet"
        return self._parser

    def parse(self, *chunks):
        events = []
        for chunk in chunks:
            events += list(self.parser.parse(multipart.to_bytes(chunk)))
        self.events += events
        return events

    def compact_events(self):
        current = None
        data = []
        for event in self.events:
            if isinstance(event, multipart.MultipartSegment):
                current = event
            elif event:
                data.append(event)
            else:
                yield current, b"".join(data)
                current = None
                data = []
        self.assertIsNone(current, "Last segment incomplete")

    def get_segment(self, index_or_name):
        allnames = []
        for i, (segment, body) in enumerate(self.compact_events()):
            allnames.append(segment.name)
            if index_or_name == i or index_or_name == segment.name:
                self.assertTrue(segment.complete)
                return segment, body
        self.fail(f"Segment {index_or_name!r} not found in {allnames!r}")

    def assertTextSegment(self, name, text, encoding="utf-8"):
        segment, body = self.get_segment(name)
        self.assertIsNone(segment.filename)
        self.assertEqual(text, body.decode(segment.charset or encoding))
        self.assertIsNone(segment.content_type)
        return segment

    def assertFileSegment(self, name, filename, data):
        segment, body = self.get_segment(name)
        self.assertEqual(filename, segment.filename)
        self.assertEqual(data, body)
        return segment


class TestPushParser(PushTestBase):
    def test_init_no_boundary(self):
        with self.assertParseError("Empty boundary", klass=multipart.ParserError):
            self.reset(boundary="")

    def test_init_bad_boundary(self):
        with self.assertParseError(
            "Invalid characters in boundary", klass=multipart.ParserError
        ):
            self.reset(boundary="foo\nbar")

    def test_header_charset(self):
        """HTTP content-type headers may declare arbitrary charsets. This is officially
        undefined and also deprected for multipart (everything should be UTF-8), but
        still used by some real-world clients. We still should not blindly trust those,
        as python knows some encodings with really bad performance (e.g. punycode) or
        ones that are no real charsets in the fist place (e.g. rot-13 or base64).

        In strict mode, we only allow UTF-8 (default), ISO-8859-1 and ASCII, covering all
        modern browsers and clients. In non-strict mode we allow most supported codecs,
        but still reject clearly broken ones (e.g. rot-13, base64, punycode).
        """
        # Valid charsets -> normalize
        self.reset(header_charset="utf8")
        self.assertEqual(self.parser.header_charset, "utf-8")
        self.reset(header_charset="latin1")
        self.assertEqual(self.parser.header_charset, "iso8859-1")
        self.reset(header_charset="US-ASCII")
        self.assertEqual(self.parser.header_charset, "ascii")

        # Unknown charsets -> reject
        with self.assertParseError(
            "Invalid or unknown charset", klass=multipart.ParserError
        ):
            self.reset(header_charset="does-not-exist")
        with self.assertParseError(
            "Invalid or unknown charset", klass=multipart.StrictParserError
        ):
            self.reset(header_charset="does-not-exist", strict=True)

        # Unusual charsets -> accept only in non-strict mode
        self.reset(header_charset="cp855")  # allowed in non-strict mode
        self.assertEqual(self.parser.header_charset, "cp855")
        with self.assertParseError(
            "Invalid or unknown charset", klass=multipart.StrictParserError
        ):
            self.reset(header_charset="cp855", strict=True)

        # Known bad charsets -> reject
        for bad in ("rot13", "punycode"):
            with self.assertParseError(
                "Invalid or unknown charset", klass=multipart.ParserError
            ):
                self.reset(header_charset=bad)
            with self.assertParseError(
                "Invalid or unknown charset", klass=multipart.StrictParserError
            ):
                self.reset(header_charset=bad, strict=True)

    def test_init_uncommon_header_charset(self):
        self.reset(header_charset="cp1252")

    @assertRaiseStrict("Boundary too long")
    def test_boundary_size_limit(self, strict):
        self.reset(boundary="x" * 1025, max_header_size=1024, strict=strict)

    def test_bad_chunk_type(self):
        with self.assertParseError(
            "Invalid chunk type", klass=multipart.ParserStateError
        ):
            self.parse(5)

    @assertRaiseStrict("Unexpected data after end of multipart stream")
    def test_data_after_terminator(self, strict):
        self.parse(b"--boundary--")
        self.parse(b"junk")

    def test_eof_before_clen(self):
        self.reset(content_length=100)
        self.parse(b"--boundary")
        with self.assertParseError(
            "Unexpected end of multipart stream (parser closed)"
        ):
            self.parse(b"")

    def test_data_after_eof(self):
        self.parse(b"--boundary--")
        assert self.parser._state == multipart._COMPLETE
        assert not self.parser.closed

        self.parse(b"")
        assert self.parser.closed

        with self.assertParseError("Parser closed"):
            self.parse(b"junk")

    def test_eof_before_terminator(self):
        self.parse(b"--boundary")
        with self.assertParseError("Unexpected end of multipart stream"):
            self.parse(b"")

    def test_data_after_clen(self):
        self.reset(content_length=12)
        with self.assertParseError("Content-Length limit exceeded"):
            self.parse(b"--boundary\r\njunk")

    def test_clen_match(self):
        self.reset(content_length=12)
        self.parse(b"--boundary--")
        assert self.parser._state is multipart._COMPLETE

    def test_junk_before(self):
        with self.assertParseError("Unexpected byte in front of first boundary"):
            self.parse(b"junk--boundary--")

    @assertRaiseStrict("Unexpected data after end of multipart stream")
    def test_junk_after(self, strict):
        self.reset(strict=strict)
        self.parse(b"--boundary--")
        self.parse(b"junk")

    def test_close_before_end(self):
        self.parse(b"--boundary")
        with self.assertParseError("Unexpected end of multipart stream"):
            self.parser.close()

    def test_autoclose(self):
        with self.parser:
            self.parse(b"--boundary--")

        self.reset()
        with self.assertParseError(
            "Unexpected end of multipart stream (parser closed)"
        ):
            with self.parser:
                self.parse(b"--boundary")

    def test_invalid_NL_delimiter(self):
        with self.assertParseError("Invalid line break after first boundary"):
            self.parse(b"--boundary\nfoo")

    def test_invalid_NL_header(self):
        with self.assertParseError("Invalid line break in segment header"):
            self.parse(b"--boundary\r\nfoo:bar\nbar:baz")

    def test_header_size_limit(self):
        self.reset(max_header_size=1024)
        self.parse(b"--boundary\r\n")
        with self.assertParseError("Maximum segment header length exceeded"):
            self.parse(b"Header: " + b"x" * (1024))

        self.reset(max_header_size=1024, strict=True)
        self.parse(b"--boundary\r\n")
        with self.assertRaisesRegex(
            multipart.MultipartError, "Maximum segment header length exceeded"
        ):
            self.parse(b"Header: " + b"x" * (1024) + b"\r\n")

    def test_header_count_limit(self):
        self.reset(max_header_count=10)
        self.parse(b"--boundary\r\n")
        for i in range(10):
            self.parse(b"Header: value\r\n")
        with self.assertParseError("Maximum segment header count exceeded"):
            self.parse(b"Header: value\r\n")

    @assertRaiseStrict("Unexpected segment header continuation")
    def test_header_continuation(self, strict):
        self.reset(strict=strict)
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data;\r\n")
        self.parse(b'\tname="foo"\r\n')
        parts = self.parse(b"\r\ndata\r\n--boundary--")
        self.assertEqual(
            [("Content-Disposition", 'form-data; name="foo"')], parts[0].headerlist
        )
        self.assertEqual(b"data", parts[1])

    def test_header_continuation_first(self):
        self.parse(b"--boundary\r\n")
        with self.assertParseError("Unexpected segment header continuation"):
            self.parse(b"\tbad: header\r\n\r\ndata\r\n--boundary--")

    def test_header_continuation_long(self):
        self.reset(max_header_size=1024)
        self.parse(b"--boundary\r\n")
        self.parse(b"Header: " + b"v" * 1000 + b"\r\n")
        with self.assertParseError("Maximum segment header length exceeded"):
            self.parse(b"\tmoooooooooooooooooooooooooore value\r\n")

    def test_header_continuation_limit(self):
        """Even in non-strict mode only allow one continuation per
        segment header."""
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data;\r\n")
        self.parse(b'\tname="foo"\r\n')
        with self.assertRaisesRegex(
            multipart.ParserLimitReached,
            "Too many segment header continuations",
        ):
            self.parse(b" value\r\n")

    def test_header_continuation_long_whitespace_padded(self):
        self.reset(max_header_size=64)
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo\r\n")
        with self.assertRaises(multipart.ParserLimitReached):
            self.parse(b" " * 65 + b"value\r\n")

    def test_header_continuation_many_unicode_whitespace(self):
        self.reset(max_header_size=64)
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo\r\n")
        # This bypasses the strict whitespace-only checks inside continuation
        # logic which operate on bytes, but should still hit the header size limit.
        with self.assertRaises(multipart.ParserLimitReached):
            self.parse(b" \xc2\xa0\r\n" * 32)

    def test_header_no_colon(self):
        with self.assertParseError("Malformed segment header"):
            self.parse(b"--boundary\r\nno-colon\r\n\r\ndata\r\n--boundary--")

    def test_header_empty_name(self):
        with self.assertParseError("Invalid segment header name"):
            self.parse(b"--boundary\r\n:empty-name\r\n\r\ndata\r\n--boundary--")

    def test_header_bad_name(self):
        for badchar in (b" ", b"\0", b"\r", b"\n", "ö".encode("utf8")):
            self.reset()
            with self.assertParseError("Invalid segment header name"):
                self.parse(
                    b"--boundary\r\n",
                    "invalid%sname:value\r\n" % badchar,
                    "\r\n",
                    "data",
                    "\r\n--boundary--",
                )

    def test_header_bad_unicode(self):
        with self.assertParseError("Segment header failed to decode"):
            self.parse(
                b"--boundary\r\n",
                b"X-SomeHeader:bad\xc3\x28value\r\n",
                "\r\n",
                "data",
                "\r\n--boundary--",
            )

    def test_header_wrong_segment_subtype(self):
        with self.assertParseError(
            "Invalid Content-Disposition segment header: Wrong type"
        ):
            self.parse(
                b"--boundary\r\n",
                "Content-Disposition: mixed\r\n",
                "\r\n",
                "data",
                "\r\n--boundary--",
            )

    def test_segment_empty_name(self):
        self.parse(b"--boundary\r\n")
        parts = self.parse(b"Content-Disposition: form-data; name\r\n\r\n")
        self.assertEqual(parts[0].name, "")
        self.parse(b"\r\n--boundary\r\n")
        parts = self.parse(b"Content-Disposition: form-data; name=\r\n\r\n")
        self.assertEqual(parts[0].name, "")
        self.parse(b"\r\n--boundary\r\n")
        parts = self.parse(b'Content-Disposition: form-data; name=""\r\n\r\n')
        self.assertEqual(parts[0].name, "")

    @assertRaiseStrict(
        "Invalid Content-Disposition segment header: Missing name option"
    )
    def test_segment_missing_name(self, strict):
        self.reset(strict=strict)
        self.parse(b"--boundary\r\n")
        parts = self.parse(b"Content-Disposition: form-data;\r\n\r\n")
        self.assertEqual(parts[0].name, "")

    def test_segment_count_limit(self):
        self.reset(max_segment_count=1)
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo\r\n")
        self.parse(b"\r\n")
        with self.assertParseError("Maximum segment count exceeded"):
            self.parse(b"\r\n--boundary\r\n")

    def test_segment_size_limit(self):
        self.reset(max_segment_size=5)
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo\r\n")
        self.parse(b"\r\n")
        with self.assertParseError("Maximum segment size exceeded"):
            self.parse(b"123456")
            self.parse(b"\r\n--boundary\r\n")

    def test_partial_parts(self):
        self.reset()
        self.assertEqual([], self.parse(b"--boundary\r\n"))
        self.assertEqual(
            [], self.parse(b'Content-Disposition: form-data; name="foo"\r\n')
        )
        part = self.parse(b"\r\n")[0]
        self.assertEqual(
            [("Content-Disposition", 'form-data; name="foo"')], part.headerlist
        )
        # Write enough body data to trigger a new part
        part = self.parse(b"body" * 10)[0]
        # Write partial boundary, should stay incomplete
        part = self.parse(b"more\r\n--boundary")[0]
        # Turn the incomplete boundary into a terminator
        parts = self.parse(b"--")
        self.assertIsNone(parts[-1])

    def test_segment_size_only_available_after_complete(self):
        self.parse(b"--boundary\r\n")
        self.parse(b'Content-Disposition: form-data; name="foo"\r\n')
        segment = self.parse(b"\r\n")[0]

        with self.assertRaises(multipart.ParserStateError):
            segment.size

        self.parse(b"hello")
        self.assertEqual(segment.bytes_received, 5)

        with self.assertRaises(multipart.ParserStateError):
            segment.size

        self.parse(b"\r\n--boundary--")
        self.assertTrue(segment.complete)
        self.assertEqual(segment.bytes_received, 5)
        self.assertEqual(segment.size, 5)

    def test_segment_size_is_cached_when_complete(self):
        self.parse(b"--boundary\r\n")
        self.parse(b'Content-Disposition: form-data; name="foo"\r\n')
        segment = self.parse(b"\r\nhello\r\n--boundary--")[0]

        self.assertTrue(segment.complete)
        self.assertEqual(segment.size, 5)
        segment.bytes_received += 1
        self.assertEqual(segment.size, 5)

    def test_segment_clen(self):
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo\r\n")
        self.parse(b"Content-Length: 10\r\n")
        self.parse(b"\r\n")
        self.parse(b"x" * 10)
        self.parse(b"\r\n--boundary--")

    def test_segment_header_trailing_whitespace(self):
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo \t\r\n")
        self.parse(b"Content-Length: 10 \r\n")
        self.parse(b"X-Foo: bar\t \r\n")
        segment = self.parse(b"\r\n")[0]
        self.parse(b"x" * 10)
        self.parse(b"\r\n--boundary--")
        self.assertEqual(
            [
                ("Content-Disposition", "form-data; name=foo"),
                ("Content-Length", "10"),
                ("X-Foo", "bar"),
            ],
            segment.headerlist,
        )
        self.assertEqual(segment.size, 10)

    def test_segment_clen_exceeded(self):
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo\r\n")
        self.parse(b"Content-Length: 10\r\n")
        self.parse(b"\r\n")
        with self.assertParseError("Segment Content-Length exceeded"):
            self.parse(b"x" * 11)
            self.parse(b"\r\n--boundary--")

    def test_segment_clen_not_reached(self):
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo\r\n")
        self.parse(b"Content-Length: 10\r\n")
        self.parse(b"\r\n")
        with self.assertParseError("Segment size does not match Content-Length header"):
            self.parse(b"x" * 9)
            self.parse(b"\r\n--boundary--")

    def test_segment_clen_bad_value(self):
        for value in ["+4", "-4", "٤"]:
            self.reset()
            self.parse("--boundary\r\n")
            self.parse("Content-Disposition: form-data; name=foo\r\n")
            with self.assertParseError("Invalid segment Content-Length header value"):
                self.parse(f"Content-Length: {value}\r\n")
                self.parse("\r\n")
                self.parse("x" * 4)
                self.parse("\r\n--boundary--")

    def test_segment_clen_repeated(self):
        self.parse("--boundary\r\n")
        self.parse("Content-Disposition: form-data; name=foo\r\n")
        with self.assertParseError("Multiple segment Content-Length headers"):
            self.parse(f"Content-Length: 1024\r\n")
            self.parse(f"Content-Length: 1024\r\n")
            self.parse("\r\n")
            self.parse("x" * 1024)
            self.parse("\r\n--boundary--")

    def test_segment_clen_limit(self):
        self.reset(max_segment_size=1024)
        self.parse("--boundary\r\n")
        self.parse("Content-Disposition: form-data; name=foo\r\n")
        with self.assertParseError(
            "Segment Content-Length larger than maximum segment size",
            multipart.ParserLimitReached,
        ):
            self.parse(f"Content-Length: 1025\r\n")
            self.parse("\r\n")
            self.parse("x" * 1024)
            self.parse("\r\n--boundary--")

    def test_segment_handle_access(self):
        self.parse(b"--boundary\r\n")
        self.parse(b"Content-Disposition: form-data; name=foo; filename=bar.txt\r\n")
        self.parse(b"Content-Type: text/x-foo; charset=ascii\r\n")
        part = self.parse(b"\r\n")[0]
        self.assertEqual(part.header("Content-Type"), "text/x-foo; charset=ascii")
        self.assertEqual(part.header("CONTENT-Type"), "text/x-foo; charset=ascii")
        self.assertEqual(part["Content-Type"], "text/x-foo; charset=ascii")
        self.assertEqual(part["CONTENT-Type"], "text/x-foo; charset=ascii")

        self.assertEqual(part.name, "foo")
        self.assertEqual(part.filename, "bar.txt")

        self.assertEqual(part.header("Missing"), None)
        self.assertEqual(part.header("Missing", 5), 5)
        with self.assertRaises(KeyError):
            part["Missing"]

    def test_part_ends_after_header(self):
        with self.assertRaises(multipart.MultipartError), self.parser:
            self.parse("--boundary\r\n", "Header: value\r\n", "\r\n--boundary--")

    def test_part_ends_in_header(self):
        with self.assertRaises(multipart.MultipartError), self.parser:
            self.parse("--boundary\r\n", "Header: value", "\r\n--boundary--")

    def test_no_terminator(self):
        with self.assertRaises(multipart.MultipartError), self.parser:
            self.parse(
                "--boundary\r\n",
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc",
            )

    def test_no_newline_after_content(self):
        with self.assertRaises(multipart.MultipartError), self.parser:
            self.parse(
                "--boundary\r\n",
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc",
                "--boundary--",
            )

    def test_no_newline_after_middle_content(self):
        with self.parser:
            self.parse(
                "--boundary\r\n",
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc",
                "--boundary\r\n"
                'Content-Disposition: form-data; name="file2"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc\r\n",
                "--boundary--",
            )
        segment, body = self.get_segment("file1")
        self.assertTrue(body.startswith(b"abc--boundary\r\n"))
        self.assertTrue(body.endswith(b"abc"))

    @assertRaiseStrict("Boundary not found in first chunk")
    def test_ignore_junk_before_start_boundary(self, strict):
        self.reset(strict=strict)
        self.parse(
            "Lots of junk lots of junk",
            "\r\n--boundary\r\n"
            'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
            "Content-Type: image/png\r\n",
            "\r\n",
            "abc\r\n",
            "--boundary--",
        )
        self.parser.close()

    def test_ignore_2byte_junk(self):
        # Edge case: First chunk is large enough to contain the entire delimiter,
        # and it contains the boundary, but junk at the beginning prevent a full
        # delimiter match.
        self.parse(
            "ll\r\n--boundary\r",
            "\n",
            'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
            "Content-Type: image/png\r\n",
            "\r\n",
            "abc\r\n",
            "--boundary--",
        )

    def test_reject_boundary_in_preamble(self):
        """The RFC defines that a boundary must not appear in segment bodies,
        but technically it is still allowed to appear in the preamble as
        long as it does not qualify as a full start delimiter (position zero,
        or separated from the preamble by CRLF). This is absurd, preambles
        are useless to begin with and the boundary appearing in the preamble
        is never intentional. Instead of silently skipping it (and the first
        segment), we assume a broken client and fail fast, even in
        non-strict mode. A clear error is better as silently loosing data.
        """
        with self.assertParseError("Unexpected byte in front of first boundary"):
            self.parse(
                "Preamble\n",
                "--boundary\r\n"
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc\r\n",
                "--boundary--",
            )

        self.reset()
        with self.assertParseError("Unexpected byte in front of first boundary"):
            self.parse("\n--boundary--")

        self.reset()
        with self.assertParseError("Unexpected byte after first boundary"):
            self.parse(
                "--boundaryy\r\n"
                "--boundary\r\n"
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc\r\n",
                "--boundary--",
            )

    def test_reject_boundary_in_payload(self):
        """The boundary delimiter (e.g. "\r\n--boundary") must not appear in segment
        bodies."""

        def assert_bad_content(*content):
            self.reset()
            with self.assertParseError("Unexpected bytes after boundary"):
                self.parse(
                    "--boundary\r\n",
                    'Content-Disposition: form-data; name="bad"\r\n',
                    "\r\n",
                    *content,
                    "\r\n--boundary--",
                    "",  # trigger close
                )

        assert_bad_content("\r\n--boundary...")
        assert_bad_content("\r\n--boundary\r")
        assert_bad_content("\r\n--boundary-")

        # This fake-boundary merges with the next real boundary into a
        # valid boundary, which is still detected as an error, but with
        # a different error message.
        # assert_bad_content("\r\n--boundary")

    def test_accept_crln_before_start_boundary(self):
        """While uncommon, a single \\r\\n before and after the first and last
        boundary should be accepted even in strict mode."""
        self.reset(strict=True)
        self.parse(
            "\r\n--boundary\r\n"
            'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
            "Content-Type: image/png\r\n",
            "\r\n",
            "abc\r\n",
            "--boundary--\r\n",
        )

    def test_allow_junk_after_end_boundary(self):
        self.parse("--boundary--\r\njunk")
        self.reset()
        self.parse(
            "--boundary\r\n"
            'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
            "Content-Type: image/png\r\n",
            "\r\n",
            "abc\r\n",
            "--boundary--\r\n",
            "junk",
        )

    def test_partial_start_boundary(self):
        self.parse(
            "--boun",
            "dary\r\n",
            'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
            "Content-Type: image/png\r\n",
            "\r\n",
            "abc\r\n",
            "--boundary--\r\n",
            "junk",
        )

    def test_tiny_chunks(self):
        payload = [
            "--boundary\r\n",
            'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
            "Content-Type: image/png\r\n",
            "\r\n",
            "abc\r\n",
            "--boundary--\r\n",
        ]

        for char in "".join(payload):
            self.parse(char)
        self.assertEqual(self.get_segment("file1")[1], b"abc")

    def test_no_boundary(self):
        with self.assertParseError(
            "Unexpected end of multipart stream (parser closed)"
        ):
            self.parse("Not a multipart message")
            self.parser.close()

        # Strict mode should fail quicker
        self.reset(strict=True)
        with self.assertParseError("Boundary not found in first chunk"):
            self.parse("Not a multipart message")

    def test_no_start_boundary(self):
        with self.assertRaises(multipart.MultipartError), self.parser:
            self.parse(
                "--bar\r\n",
                "--nonsense\r\n"
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc",
                "\r\n--nonsense--",
            )

    def test_no_end_boundary(self):
        with self.assertRaises(multipart.MultipartError):
            self.parse(
                "--boundary\r\n",
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc\r\n",
            )
            self.parser.close()

    def test_empty_part(self):
        self.parse("--boundary\r\n", "--boundary--")
        with self.assertRaises(multipart.MultipartError):
            self.parser.close()

    def test_invalid_header(self):
        with self.assertRaises(multipart.MultipartError):
            self.parse(
                "--boundary\r\n",
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "Bad header\r\n",
                "\r\n",
                "abc" * 1024,
                "\r\n--boundary--",
            )

    def test_invalid_header_name(self):
        with self.assertRaises(multipart.MultipartError):
            self.parse(
                "--boundary\r\n",
                'Content-Disposition: form-data; name="file1"; filename="random.png"\r\n',
                "Content-Type: image/png\r\n",
                "Bad header: value\r\n",
                "\r\n",
                "abc" * 1024,
                "\r\n--boundary--",
            )

    def test_no_disposition_header(self):
        with self.assertRaises(multipart.MultipartError):
            self.parse(
                "--boundary\r\n",
                "Content-Type: image/png\r\n",
                "\r\n",
                "abc" * 1024 + "\r\n",
                "--boundary--",
            )

    def test_error_property(self):
        with self.assertRaises(multipart.MultipartError):
            self.parse("--boundary\r\njunk\r\n\r\n--boundary--")
        self.assertIsInstance(self.parser.error, multipart.ParserError)

    def test_error_twice(self):
        with self.assertRaises(multipart.ParserError):
            self.parse("--boundary\r\njunk\r\n\r\n--boundary--")
        first_error = self.parser.error
        self.assertIsInstance(first_error, multipart.ParserError)
        # The first error should stick
        with self.assertRaises(multipart.ParserStateError):
            self.parse("more junk")
        self.assertIs(self.parser.error, first_error)
        with self.assertRaises(multipart.ParserError):
            self.parser.close()
        self.assertIs(self.parser.error, first_error)

    def test_names_from_hell(self):
        self.reset(strict=True)
        # The most error prone segment name or filename I could come up with
        teststring = 'test \\ \\\\ ; ö " = ;'
        # These are the actual bytes generated by Firefox 131 or Chrome 129, I
        # just replaced the boundary for an easier read.
        self.parse(
            b"--boundary\r\n"
            b'Content-Disposition: form-data; name="test \\ \\\\ ; \xc3\xb6 %22 = ;"; filename="test \\ \\\\ ; \xc3\xb6 %22 = ;"\r\n'
            b"Content-Type: application/octet-stream\r\n"
            b"\r\n"
            b'test \\ \\\\ ; \xc3\xb6 " = ;'
            b"\r\n--boundary--\r\n",
        )
        self.assertFileSegment(teststring, teststring, teststring.encode("utf8"))


def make_readfunc(chunks):
    """Create a function that behaves like ByteIO.read(n), but does not merge
    the input chunks into a continuous stream. The returned chunks are instead
    limited by both the n parameter, and the chunk borders within the source
    data."""
    chunks = deque(chunks)

    def readfunc(n):
        if n is None or n < 0:
            chunk = b"".join(chunks)
            chunks.clear()
            return chunk

        if not chunks:
            return b""

        chunk = chunks.popleft()
        if len(chunk) > n:
            chunk, more = chunk[:n], chunk[n:]
            chunks.appendleft(more)
        return chunk

    return readfunc


class TestPushParserBlocking(PushTestBase):
    """Tests specific to the parse_blocking() method."""

    def parses_full(self, *chunks, **args):
        readfunc = make_readfunc(chunks)
        self.events = list(self.parser.parse_blocking(readfunc, **args))
        return self.events

    def test_bad_chunk_size(self):
        with self.assertRaises(AssertionError):
            self.parses_full(chunk_size=0)
        with self.assertRaises(AssertionError):
            self.parses_full(chunk_size=-1)
        with self.assertRaises(TypeError):
            self.parses_full(chunk_size=None)

    def _make_teststream(self, name, text):
        chunks = [
            b"--boundary\r\n",
            f"Content-Disposition: form-data; name={name}\r\n".encode("utf-8"),
            b"\r\n",
            text.encode("utf-8"),
            b"\r\n--boundary--",
        ]
        return chunks, sum(map(len, chunks))

    def test_clen_missing(self):
        chunks, clen = self._make_teststream("foo", "text")
        self.parses_full(*chunks)
        self.assertTextSegment("foo", "text")

    def test_clen_correct(self):
        chunks, clen = self._make_teststream("foo", "text")
        self.reset(content_length=clen)
        self.parses_full(*chunks)
        self.assertTextSegment("foo", "text")

    def test_clen_smaller_than_content(self):
        chunks, clen = self._make_teststream("foo", "text")
        self.reset(content_length=clen - 1)
        with self.assertParseError("Unexpected end of multipart stream"):
            self.parses_full(*chunks)

    def test_clen_larger_than_content(self):
        chunks, clen = self._make_teststream("foo", "text")
        with self.assertParseError("Unexpected end of multipart stream"):
            self.reset(content_length=clen)
            self.parses_full(*chunks[:-1], chunks[-1][:-1])

    def test_clen_larger_than_stream(self):
        # Content length larger than multipart stream.
        # Currently not an error because we only care about if we can parse the
        # multipart stream completely.
        chunks, clen = self._make_teststream("foo", "text")
        self.reset(content_length=clen + 1)
        self.parses_full(*chunks)
        self.assertTextSegment("foo", "text")


class TestPushParserAsync(TestPushParserBlocking):
    """Tests specific to the parse_async() method."""

    def parses_full(self, *chunks, **args):
        readfunc = make_readfunc(chunks)

        async def async_readfunc(n):
            await asyncio.sleep(0)
            return readfunc(n)

        async def parse():
            events = []
            async for event in self.parser.parse_async(async_readfunc, **args):
                events.append(event)
            return events

        self.events = list(asyncio.run(parse()))
        return self.events


legacy_tests = {}
legacy_tests["firefox3-2png1txt"] = [
    b"-----------------------------186454651713519341951581030105\r\n",
    b'Content-Disposition: form-data; name="file1"; filename="anchor.png"\r\n',
    b"Content-Type: image/png\r\n",
    b"\r\n",
    b"[file1-data]\r\n",
    b"-----------------------------186454651713519341951581030105\r\n",
    b'Content-Disposition: form-data; name="file2"; filename="application_edit.png"\r\n',
    b"Content-Type: image/png\r\n",
    b"\r\n",
    b"[file2-data]\r\n",
    b"-----------------------------186454651713519341951581030105\r\n",
    b'Content-Disposition: form-data; name="text"\r\n',
    b"\r\n",
    b"[Text]\r\n",
    b"-----------------------------186454651713519341951581030105--\r\n",
]
legacy_tests["firefox3-2pnglongtext"] = [
    b"-----------------------------14904044739787191031754711748\r\n",
    b'Content-Disposition: form-data; name="file1"; filename="accept.png"\r\n',
    b"Content-Type: image/png\r\n",
    b"\r\n",
    b"[file1-data]\r\n",
    b"-----------------------------14904044739787191031754711748\r\n",
    b'Content-Disposition: form-data; name="file2"; filename="add.png"\r\n',
    b"Content-Type: image/png\r\n",
    b"\r\n",
    b"[file2-data]\r\n",
    b"-----------------------------14904044739787191031754711748\r\n",
    b'Content-Disposition: form-data; name="text"\r\n',
    b"\r\n",
    b"[Text]\r\n",
    b"-----------------------------14904044739787191031754711748--\r\n",
]
legacy_tests["opera8-2png1txt"] = [
    b"------------zEO9jQKmLc2Cq88c23Dx19\r\n",
    b'Content-Disposition: form-data; name="file1"; filename="arrow_branch.png"\r\n',
    b"Content-Type: image/png\r\n",
    b"\r\n",
    b"[file1-data]\r\n",
    b"------------zEO9jQKmLc2Cq88c23Dx19\r\n",
    b'Content-Disposition: form-data; name="file2"; filename="award_star_bronze_1.png"\r\n',
    b"Content-Type: image/png\r\n",
    b"\r\n",
    b"[file2-data]\r\n",
    b"------------zEO9jQKmLc2Cq88c23Dx19\r\n",
    b'Content-Disposition: form-data; name="text"\r\n',
    b"\r\n",
    b"[Text]\r\n",
    b"------------zEO9jQKmLc2Cq88c23Dx19--\r\n",
]
legacy_tests["webkit3-2png1txt"] = [
    b"------WebKitFormBoundaryjdSFhcARk8fyGNy6\r\n",
    b'Content-Disposition: form-data; name="file1"; filename="gtk-apply.png"\r\n',
    b"Content-Type: image/png\r\n",
    b"\r\n",
    b"[file1-data]\r\n",
    b"------WebKitFormBoundaryjdSFhcARk8fyGNy6\r\n",
    b'Content-Disposition: form-data; name="file2"; filename="gtk-no.png"\r\n',
    b"Content-Type: image/png\r\n",
    b"\r\n",
    b"[file2-data]\r\n",
    b"------WebKitFormBoundaryjdSFhcARk8fyGNy6\r\n",
    b'Content-Disposition: form-data; name="text"\r\n',
    b"\r\n",
    b"[Text]\r\n",
    b"------WebKitFormBoundaryjdSFhcARk8fyGNy6--\r\n",
]
legacy_tests["ie6-2png1txt"] = [
    b"-----------------------------7d91b03a20128\r\n",
    b'Content-Disposition: form-data; name="file1"; filename="C:\\Python25\\wztest\\werkzeug-main\\tests\\multipart\\firefox3-2png1txt\\file1.png"\r\n',
    b"Content-Type: image/x-png\r\n",
    b"\r\n",
    b"[file1-data]\r\n",
    b"-----------------------------7d91b03a20128\r\n",
    b'Content-Disposition: form-data; name="file2"; filename="C:\\Python25\\wztest\\werkzeug-main\\tests\\multipart\\firefox3-2png1txt\\file2.png"\r\n',
    b"Content-Type: image/x-png\r\n",
    b"\r\n",
    b"[file2-data]\r\n",
    b"-----------------------------7d91b03a20128\r\n",
    b'Content-Disposition: form-data; name="text"\r\n',
    b"\r\n",
    b"[Text]\r\n",
    b"-----------------------------7d91b03a20128--\r\n",
]


browser_test_cases = {}
browser_test_cases["firefox3-2png1txt"] = {
    "data": b64decode(
        b"""
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0xODY0NTQ2NTE3MTM1MTkzNDE5NTE1ODEwMzAx
MDUNCkNvbnRlbnQtRGlzcG9zaXRpb246IGZvcm0tZGF0YTsgbmFtZT0iZmlsZTEiOyBmaWxlbmFt
ZT0iYW5jaG9yLnBuZyINCkNvbnRlbnQtVHlwZTogaW1hZ2UvcG5nDQoNColQTkcNChoKAAAADUlI
RFIAAAAQAAAAEAgGAAAAH/P/YQAAAARnQU1BAACvyDcFiukAAAAZdEVYdFNvZnR3YXJlAEFkb2Jl
IEltYWdlUmVhZHlxyWU8AAABnUlEQVQ4y6VTMWvCQBS+qwEFB10KGaS1P6FDpw7SrVvzAwRRx04V
Ck4K6iAoDhLXdhFcW9qhZCk4FQoW0gp2U4lQRDAUS4hJmn5Xgg2lsQ198PHu3b3vu5d3L9S2bfIf
47wOer1ewzTNtGEYBP48kUjkfsrb8BIAMb1cLovwRfi07wrYzcCr4/1/Am4FzzhzBGZeefR7E7vd
7j0Iu4wYjUYDBMfD0dBiMUQfstns3toKkHgF6EgmqqruW6bFiHcsxr70awVu63Q6NiOmUinquwfM
dF1f28CVgCRJx0jMAQ1BEFquRn7CbYVCYZVbr9dbnJMohoIh9kViu90WEW9nMpmxu4JyubyF/VEs
FiNcgCPyoyxiu7XhCPBzdU4s652VnUccbDabPLyN2C6VSmwdhFgel5DB84AJb64mEUlvmqadTKcv
40gkUkUsg1DjeZ7iRsrWgByP71T7/afxYrHIYry/eoBD9mxsaK4VRamFw2EBQknMAWGvRClNTpQJ
AfkCxFNgBmiez1ipVA4hdgQcOD/TLfylKIo3vubgL/YBnIw+ioOMLtwAAAAASUVORK5CYIINCi0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tMTg2NDU0NjUxNzEzNTE5MzQxOTUxNTgxMDMwMTA1
DQpDb250ZW50LURpc3Bvc2l0aW9uOiBmb3JtLWRhdGE7IG5hbWU9ImZpbGUyIjsgZmlsZW5hbWU9
ImFwcGxpY2F0aW9uX2VkaXQucG5nIg0KQ29udGVudC1UeXBlOiBpbWFnZS9wbmcNCg0KiVBORw0K
GgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0U29mdHdh
cmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAJRSURBVBgZpcHda81xHMDx9+d3fudYzuYw2RaZ5yTW
olEiuZpCSjGJFEktUUr8A6ZxQZGHmDtqdrGUXHgoeZqSp1F2bLFWjtkOB8PZzvmd7+djv5XaBRfL
6yVmxv+QjQeu7l25uuZYJmtxM0AVU8Wpw9RQU8w51AxzDqfKhFjwq6Mjdbj1RN0Zv2ZFzaloUdwr
L2Is4r+y7hRwxs8G5mUzPxmrwcA8hvnmjIZtcxmr3Y09hHwzJZQvOAwwNZyCYqgaThVXMFzBCD7f
Jfv8MpHiKvaV3ePV2f07fMwIiSeIGeYJJoao4HmCiIeIQzPXifY+paJqO4lZi/nWPZ/krabjvlNH
yANMBAQiBiqgakQMCunbxHJviM9bQeZdBzHJUzKhguLJlQnf1BghAmZ4gImAgAjk++8jP56QmL2G
XG8zsfFCz8skA1mQXKbaU3X8ISIgQsgDcun7FL7cJjFnLUMfLyLRr0SLS4hbhiup5Szd19rpFYKA
ESKICCERoS95neyHmyTmbmAodQ4vGpAfmEn6YTtTahv4ODiRkGdOCUUAAUSE/uQNfqTaKFu4jvyn
JiIxIzcwg/SjF1RsOk9R+QJMlZCvqvwhQFdbM4XvrynIVHpfn2ZSWYyhzHS+PUtSueUC0cQ0QmpG
yE9197TUnwzq1DnUKbXSxOb6S7xtPkjngzbGVVbzvS/FjaGt9DU8xlRRJdTCMDEzRjuyZ1FwaFe9
j+d4eecaPd1dPxNTSlfWHm1v5y/EzBitblXp4JLZ5f6yBbOwaK5tsD+9c33jq/f8w2+mRSjOllPh
kAAAAABJRU5ErkJggg0KLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0xODY0NTQ2NTE3MTM1
MTkzNDE5NTE1ODEwMzAxMDUNCkNvbnRlbnQtRGlzcG9zaXRpb246IGZvcm0tZGF0YTsgbmFtZT0i
dGV4dCINCg0KZXhhbXBsZSB0ZXh0DQotLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLTE4NjQ1
NDY1MTcxMzUxOTM0MTk1MTU4MTAzMDEwNS0tDQo="""
    ),
    "boundary": "---------------------------186454651713519341951581030105",
    "files": {
        "file1": (
            "anchor.png",
            "image/png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0
U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAGdSURBVDjLpVMxa8JAFL6rAQUHXQoZpLU/
oUOnDtKtW/MDBFHHThUKTgrqICgOEtd2EVxb2qFkKTgVChbSCnZTiVBEMBRLiEmafleCDaWxDX3w
8e7dve+7l3cv1LZt8h/jvA56vV7DNM20YRgE/jyRSOR+ytvwEgAxvVwui/BF+LTvCtjNwKvj/X8C
bgXPOHMEZl559HsTu93uPQi7jBiNRgMEx8PR0GIxRB+y2eze2gqQeAXoSCaqqu5bpsWIdyzGvvRr
BW7rdDo2I6ZSKeq7B8x0XV/bwJWAJEnHSMwBDUEQWq5GfsJthUJhlVuv11uckyiGgiH2RWK73RYR
b2cymbG7gnK5vIX9USwWI1yAI/KjLGK7teEI8HN1TizrnZWdRxxsNps8vI3YLpVKbB2EWB6XkMHz
gAlvriYRSW+app1Mpy/jSCRSRSyDUON5nuJGytaAHI/vVPv9p/FischivL96gEP2bGxorhVFqYXD
YQFCScwBYa9EKU1OlAkB+QLEU2AGaJ7PWKlUDiF2BBw4P9Mt/KUoije+5uAv9gGcjD6Kg4wu3AAA
AABJRU5ErkJggg=="""
            ),
        ),
        "file2": (
            "application_edit.png",
            "image/png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0
U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAJRSURBVBgZpcHda81xHMDx9+d3fudYzuYw
2RaZ5yTWolEiuZpCSjGJFEktUUr8A6ZxQZGHmDtqdrGUXHgoeZqSp1F2bLFWjtkOB8PZzvmd7+dj
v5XaBRfL6yVmxv+QjQeu7l25uuZYJmtxM0AVU8Wpw9RQU8w51AxzDqfKhFjwq6Mjdbj1RN0Zv2ZF
zaloUdwrL2Is4r+y7hRwxs8G5mUzPxmrwcA8hvnmjIZtcxmr3Y09hHwzJZQvOAwwNZyCYqgaThVX
MFzBCD7fJfv8MpHiKvaV3ePV2f07fMwIiSeIGeYJJoao4HmCiIeIQzPXifY+paJqO4lZi/nWPZ/k
rabjvlNHyANMBAQiBiqgakQMCunbxHJviM9bQeZdBzHJUzKhguLJlQnf1BghAmZ4gImAgAjk++8j
P56QmL2GXG8zsfFCz8skA1mQXKbaU3X8ISIgQsgDcun7FL7cJjFnLUMfLyLRr0SLS4hbhiup5Szd
19rpFYKAESKICCERoS95neyHmyTmbmAodQ4vGpAfmEn6YTtTahv4ODiRkGdOCUUAAUSE/uQNfqTa
KFu4jvynJiIxIzcwg/SjF1RsOk9R+QJMlZCvqvwhQFdbM4XvrynIVHpfn2ZSWYyhzHS+PUtSueUC
0cQ0QmpGyE9197TUnwzq1DnUKbXSxOb6S7xtPkjngzbGVVbzvS/FjaGt9DU8xlRRJdTCMDEzRjuy
Z1FwaFe9j+d4eecaPd1dPxNTSlfWHm1v5y/EzBitblXp4JLZ5f6yBbOwaK5tsD+9c33jq/f8w2+m
RSjOllPhkAAAAABJRU5ErkJggg=="""
            ),
        ),
    },
    "forms": {"text": "example text"},
}

browser_test_cases["firefox3-2pnglongtext"] = {
    "data": b64decode(
        b"""
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0xNDkwNDA0NDczOTc4NzE5MTAzMTc1NDcxMTc0
OA0KQ29udGVudC1EaXNwb3NpdGlvbjogZm9ybS1kYXRhOyBuYW1lPSJmaWxlMSI7IGZpbGVuYW1l
PSJhY2NlcHQucG5nIg0KQ29udGVudC1UeXBlOiBpbWFnZS9wbmcNCg0KiVBORw0KGgoAAAANSUhE
UgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0U29mdHdhcmUAQWRvYmUg
SW1hZ2VSZWFkeXHJZTwAAAKfSURBVDjLpZPrS1NhHMf9O3bOdmwDCWREIYKEUHsVJBI7mg3FvCxL
09290jZj2EyLMnJexkgpLbPUanNOberU5taUMnHZUULMvelCtWF0sW/n7MVMEiN64AsPD8/n83uu
cQDi/id/DBT4Dolypw/qsz0pTMbj/WHpiDgsdSUyUmeiPt2+V7SrIM+bSss8ySGdR4abQQv6lrui
6VxsRonrGCS9VEjSQ9E7CtiqdOZ4UuTqnBHO1X7YXl6Daa4yGq7vWO1D40wVDtj4kWQbn94myPGk
CDPdSesczE2sCZShwl8CzcwZ6NiUs6n2nYX99T1cnKqA2EKui6+TwphA5k4yqMayopU5mANV3lNQ
TBdCMVUA9VQh3GuDMHiVcLCS3J4jSLhCGmKCjBEx0xlshjXYhApfMZRP5CyYD+UkG08+xt+4wLVQ
ZA1tzxthm2tEfD3JxARH7QkbD1ZuozaggdZbxK5kAIsf5qGaKMTY2lAU/rH5HW3PLsEwUYy+YCcE
RmIjJpDcpzb6l7th9KtQ69fi09ePUej9l7cx2DJbD7UrG3r3afQHOyCo+V3QQzE35pvQvnAZukk5
zL5qRL59jsKbPzdheXoBZc4saFhBS6AO7V4zqCpiawuptwQG+UAa7Ct3UT0hh9p9EnXT5Vh6t4C2
2QaUDh6HwnECOmcO7K+6kW49DKqS2DrEZCtfuI+9GrNHg4fMHVSO5kE7nAPVkAxKBxcOzsajpS4Y
h4ohUPPWKTUh3PaQEptIOr6BiJjcZXCwktaAGfrRIpwblqOV3YKdhfXOIvBLeREWpnd8ynsaSJoy
ESFphwTtfjN6X1jRO2+FxWtCWksqBApeiFIR9K6fiTpPiigDoadqCEag5YUFKl6Yrciw0VOlhOiv
v/Ff8wtn0KzlebrUYwAAAABJRU5ErkJggg0KLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0x
NDkwNDA0NDczOTc4NzE5MTAzMTc1NDcxMTc0OA0KQ29udGVudC1EaXNwb3NpdGlvbjogZm9ybS1k
YXRhOyBuYW1lPSJmaWxlMiI7IGZpbGVuYW1lPSJhZGQucG5nIg0KQ29udGVudC1UeXBlOiBpbWFn
ZS9wbmcNCg0KiVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK
6QAAABl0RVh0U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAJvSURBVDjLpZPrS5NhGIf9
W7YvBYOkhlkoqCklWChv2WyKik7blnNris72bi6dus0DLZ0TDxW1odtopDs4D8MDZuLU0kXq61Ci
jSIIasOvv94VTUfLiB74fXngup7nvrnvJABJ/5PfLnTTdcwOj4RsdYmo5glBWP6iOtzwvIKSWstI
0Wgx80SBblpKtE9KQs/We7EaWoT/8wbWP61gMmCH0lMDvokT4j25TiQU/ITFkek9Ow6+7WH2gwsm
ahCPdwyw75uw9HEO2gUZSkfyI9zBPCJOoJ2SMmg46N61YO/rNoa39Xi41oFuXysMfh36/Fp0b7bA
fWAH6RGi0HglWNCbzYgJaFjRv6zGuy+b9It96N3SQvNKiV9HvSaDfFEIxXItnPs23BzJQd6DDEVM
0OKsoVwBG/1VMzpXVWhbkUM2K4oJBDYuGmbKIJ0qxsAbHfRLzbjcnUbFBIpx/qH3vQv9b3U03IQ/
HfFkERTzfFj8w8jSpR7GBE123uFEYAzaDRIqX/2JAtJbDat/COkd7CNBva2cMvq0MGxp0PRSCPF8
BXjWG3FgNHc9XPT71Ojy3sMFdfJRCeKxEsVtKwFHwALZfCUk3tIfNR8XiJwc1LmL4dg141JPKtj3
WUdNFJqLGFVPC4OkR4BxajTWsChY64wmCnMxsWPCHcutKBxMVp5mxA1S+aMComToaqTRUQknLTH6
2kHOVEE+VQnjahscNCy0cMBWsSI0TCQcZc5ALkEYckL5A5noWSBhfm2AecMAjbcRWV0pUTh0HE64
TNf0mczcnnQyu/MilaFJCae1nw2fbz1DnVOxyGTlKeZft/Ff8x1BRssfACjTwQAAAABJRU5ErkJg
gg0KLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0xNDkwNDA0NDczOTc4NzE5MTAzMTc1NDcx
MTc0OA0KQ29udGVudC1EaXNwb3NpdGlvbjogZm9ybS1kYXRhOyBuYW1lPSJ0ZXh0Ig0KDQotLWxv
bmcgdGV4dA0KLS13aXRoIGJvdW5kYXJ5DQotLWxvb2thbGlrZXMtLQ0KLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0xNDkwNDA0NDczOTc4NzE5MTAzMTc1NDcxMTc0OC0tDQo="""
    ),
    "boundary": "---------------------------14904044739787191031754711748",
    "files": {
        "file1": (
            "accept.png",
            "image/png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0
U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAKfSURBVDjLpZPrS1NhHMf9O3bOdmwDCWRE
IYKEUHsVJBI7mg3FvCxL09290jZj2EyLMnJexkgpLbPUanNOberU5taUMnHZUULMvelCtWF0sW/n
7MVMEiN64AsPD8/n83uucQDi/id/DBT4Dolypw/qsz0pTMbj/WHpiDgsdSUyUmeiPt2+V7SrIM+b
Sss8ySGdR4abQQv6lrui6VxsRonrGCS9VEjSQ9E7CtiqdOZ4UuTqnBHO1X7YXl6Daa4yGq7vWO1D
40wVDtj4kWQbn94myPGkCDPdSesczE2sCZShwl8CzcwZ6NiUs6n2nYX99T1cnKqA2EKui6+TwphA
5k4yqMayopU5mANV3lNQTBdCMVUA9VQh3GuDMHiVcLCS3J4jSLhCGmKCjBEx0xlshjXYhApfMZRP
5CyYD+UkG08+xt+4wLVQZA1tzxthm2tEfD3JxARH7QkbD1ZuozaggdZbxK5kAIsf5qGaKMTY2lAU
/rH5HW3PLsEwUYy+YCcERmIjJpDcpzb6l7th9KtQ69fi09ePUej9l7cx2DJbD7UrG3r3afQHOyCo
+V3QQzE35pvQvnAZukk5zL5qRL59jsKbPzdheXoBZc4saFhBS6AO7V4zqCpiawuptwQG+UAa7Ct3
UT0hh9p9EnXT5Vh6t4C22QaUDh6HwnECOmcO7K+6kW49DKqS2DrEZCtfuI+9GrNHg4fMHVSO5kE7
nAPVkAxKBxcOzsajpS4Yh4ohUPPWKTUh3PaQEptIOr6BiJjcZXCwktaAGfrRIpwblqOV3YKdhfXO
IvBLeREWpnd8ynsaSJoyESFphwTtfjN6X1jRO2+FxWtCWksqBApeiFIR9K6fiTpPiigDoadqCEag
5YUFKl6Yrciw0VOlhOivv/Ff8wtn0KzlebrUYwAAAABJRU5ErkJggg=="""
            ),
        ),
        "file2": (
            "add.png",
            "image/png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0
U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAJvSURBVDjLpZPrS5NhGIf9W7YvBYOkhlko
qCklWChv2WyKik7blnNris72bi6dus0DLZ0TDxW1odtopDs4D8MDZuLU0kXq61CijSIIasOvv94V
TUfLiB74fXngup7nvrnvJABJ/5PfLnTTdcwOj4RsdYmo5glBWP6iOtzwvIKSWstI0Wgx80SBblpK
tE9KQs/We7EaWoT/8wbWP61gMmCH0lMDvokT4j25TiQU/ITFkek9Ow6+7WH2gwsmahCPdwyw75uw
9HEO2gUZSkfyI9zBPCJOoJ2SMmg46N61YO/rNoa39Xi41oFuXysMfh36/Fp0b7bAfWAH6RGi0Hgl
WNCbzYgJaFjRv6zGuy+b9It96N3SQvNKiV9HvSaDfFEIxXItnPs23BzJQd6DDEVM0OKsoVwBG/1V
MzpXVWhbkUM2K4oJBDYuGmbKIJ0qxsAbHfRLzbjcnUbFBIpx/qH3vQv9b3U03IQ/HfFkERTzfFj8
w8jSpR7GBE123uFEYAzaDRIqX/2JAtJbDat/COkd7CNBva2cMvq0MGxp0PRSCPF8BXjWG3FgNHc9
XPT71Ojy3sMFdfJRCeKxEsVtKwFHwALZfCUk3tIfNR8XiJwc1LmL4dg141JPKtj3WUdNFJqLGFVP
C4OkR4BxajTWsChY64wmCnMxsWPCHcutKBxMVp5mxA1S+aMComToaqTRUQknLTH62kHOVEE+VQnj
ahscNCy0cMBWsSI0TCQcZc5ALkEYckL5A5noWSBhfm2AecMAjbcRWV0pUTh0HE64TNf0mczcnnQy
u/MilaFJCae1nw2fbz1DnVOxyGTlKeZft/Ff8x1BRssfACjTwQAAAABJRU5ErkJggg=="""
            ),
        ),
    },
    "forms": {"text": "--long text\r\n--with boundary\r\n--lookalikes--"},
}

browser_test_cases["opera8-2png1txt"] = {
    "data": b64decode(
        b"""
LS0tLS0tLS0tLS0tekVPOWpRS21MYzJDcTg4YzIzRHgxOQ0KQ29udGVudC1EaXNwb3NpdGlvbjog
Zm9ybS1kYXRhOyBuYW1lPSJmaWxlMSI7IGZpbGVuYW1lPSJhcnJvd19icmFuY2gucG5nIg0KQ29u
dGVudC1UeXBlOiBpbWFnZS9wbmcNCg0KiVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9h
AAAABGdBTUEAAK/INwWK6QAAABl0RVh0U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAHY
SURBVDjLlVLPS1RxHJynpVu7KEn0Vt+2l6IO5qGCIsIwCPwD6hTUaSk6REoUHeoQ0qVAMrp0COpY
0SUIPVRgSl7ScCUTst6zIoqg0y7lvpnPt8MWKuuu29w+hxnmx8dzzmE5+l7mxk1u/a3Dd/ejDjSs
II/m3vjJ9MF0yt93ZuTkdD0CnnMO/WOnmsxsJp3yd2zfvA3mHOa+zuHTjy/zojrvHX1YqunAZE9M
lpUcZAaZQBNIZUg9XdPBP5wePuEO7eyGQXg29QL3jz3y1oqwbvkhCuYEOQMp/HeJohCbICMUVwr0
DvZcOnK9u7GmQNmBQLJCgORxkneqRmAs0BFmDi0bW9E72PPda/BikwWi0OEHkNR14MrewsTAZF+l
AAWZEH6LUCwUkUlntrS1tiG5IYlEc6LcjYjSYuncngtdhakbM5dXlhgTNEMYLqB9q49MKgsPjTBX
ntVgkDNIgmI1VY2Q7QzgJ9rx++ci3ofziBYiiELQEUAyhB/D29M3Zy+uIkDIhGYvgeKvIkbHxz6T
evzq6ut+ANh9fldetMn80OzZVVdgLFjBQ0tpEz68jcB4ifx3pQeictVXIEETnBPCKMLEwBIZAPJD
767V/ETGwsjzYYiC6vzEP9asLo3SGuQvAAAAAElFTkSuQmCCDQotLS0tLS0tLS0tLS16RU85alFL
bUxjMkNxODhjMjNEeDE5DQpDb250ZW50LURpc3Bvc2l0aW9uOiBmb3JtLWRhdGE7IG5hbWU9ImZp
bGUyIjsgZmlsZW5hbWU9ImF3YXJkX3N0YXJfYnJvbnplXzEucG5nIg0KQ29udGVudC1UeXBlOiBp
bWFnZS9wbmcNCg0KiVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/I
NwWK6QAAABl0RVh0U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAJvSURBVDjLhZNNSFRR
FIC/N++9eWMzhkl/ZJqFMQMRFvTvImkXSdKiVRAURBRRW1eZA9EqaNOiFlZEtQxKyrJwUS0K+qEQ
zaTE/AtLHR3HmffuvafFNINDWGdz7z2c7+Nyzr2WiFAIffaMBDW1+B0diAgYgxiDiCDG4DU1QfcL
os+fWAXGYUGIUsXiAliUFER+sBAhVCIIVB7QGtEat1oTbcwVz2LMfwR+gPg+oY0bEa3x6sHdUoVd
niMUj0M2i/j+PwVJa2QUu7YWp34D7mqNWdNApD6Ks24dpvcL4gfJRQXevbutjI4lGRzCS9iYukPo
5dvxVqWQvn6k/2uyoudd60LGEhG43VBGyI4j2ADZ7vDJ8DZ9Img4hw4cvO/3UZ1vH3p7lrWRLwGV
neD4y6G84NaOYSoTVYIFIiAGvXI3OWctJv0TW03jZb5gZSfzl9YBpMcIzUwdzQsuVR9EyR3TeCqm
6w5jZiZQMz8xsxOYzDTi50AMVngJNgrnUweRbwMPiLpHrOJDOl9Vh6HD7GyO52qa0VPj6MwUJpNC
5mYQS/DUJLH3zzRp1cqN8YulTUyODBBzt4X6Ou870z2I8ZHsHJLLYNQ8jusQ6+2exJf9BfivKdAy
mKZiaVdodhBRAagAjIbgzxp20lwb6Vp0jADYkQO6IpHfuoqInSJUVoE2HrpyRQ1tic2LC9p3lSHW
Ph2rJfL1MeVP2weWvHp8s3ziNZ49i1q6HrR1YHGBNnt1dG2Z++gC4TdvrqNkK1eHj7ljQ/ujHx6N
yPw8BFIiKPmNpKar7P7xb/zyT9P+o7OYvzzYSUt8U+TzxytodixEfgN3CFlQMNAcMgAAAABJRU5E
rkJggg0KLS0tLS0tLS0tLS0tekVPOWpRS21MYzJDcTg4YzIzRHgxOQ0KQ29udGVudC1EaXNwb3Np
dGlvbjogZm9ybS1kYXRhOyBuYW1lPSJ0ZXh0Ig0KDQpibGFmYXNlbCDDtsOkw7wNCi0tLS0tLS0t
LS0tLXpFTzlqUUttTGMyQ3E4OGMyM0R4MTktLQ0K"""
    ),
    "boundary": "----------zEO9jQKmLc2Cq88c23Dx19",
    "files": {
        "file1": (
            "arrow_branch.png",
            "image/png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0
U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAHYSURBVDjLlVLPS1RxHJynpVu7KEn0Vt+2
l6IO5qGCIsIwCPwD6hTUaSk6REoUHeoQ0qVAMrp0COpY0SUIPVRgSl7ScCUTst6zIoqg0y7lvpnP
t8MWKuuu29w+hxnmx8dzzmE5+l7mxk1u/a3Dd/ejDjSsII/m3vjJ9MF0yt93ZuTkdD0CnnMO/WOn
msxsJp3yd2zfvA3mHOa+zuHTjy/zojrvHX1YqunAZE9MlpUcZAaZQBNIZUg9XdPBP5wePuEO7eyG
QXg29QL3jz3y1oqwbvkhCuYEOQMp/HeJohCbICMUVwr0DvZcOnK9u7GmQNmBQLJCgORxkneqRmAs
0BFmDi0bW9E72PPda/BikwWi0OEHkNR14MrewsTAZF+lAAWZEH6LUCwUkUlntrS1tiG5IYlEc6Lc
jYjSYuncngtdhakbM5dXlhgTNEMYLqB9q49MKgsPjTBXntVgkDNIgmI1VY2Q7QzgJ9rx++ci3ofz
iBYiiELQEUAyhB/D29M3Zy+uIkDIhGYvgeKvIkbHxz6Tevzq6ut+ANh9fldetMn80OzZVVdgLFjB
Q0tpEz68jcB4ifx3pQeictVXIEETnBPCKMLEwBIZAPJD767V/ETGwsjzYYiC6vzEP9asLo3SGuQv
AAAAAElFTkSuQmCC"""
            ),
        ),
        "file2": (
            "award_star_bronze_1.png",
            "image/png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0
U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAJvSURBVDjLhZNNSFRRFIC/N++9eWMzhkl/
ZJqFMQMRFvTvImkXSdKiVRAURBRRW1eZA9EqaNOiFlZEtQxKyrJwUS0K+qEQzaTE/AtLHR3Hmffu
vafFNINDWGdz7z2c7+Nyzr2WiFAIffaMBDW1+B0diAgYgxiDiCDG4DU1QfcLos+fWAXGYUGIUsXi
AliUFER+sBAhVCIIVB7QGtEat1oTbcwVz2LMfwR+gPg+oY0bEa3x6sHdUoVdniMUj0M2i/j+PwVJ
a2QUu7YWp34D7mqNWdNApD6Ks24dpvcL4gfJRQXevbutjI4lGRzCS9iYukPo5dvxVqWQvn6k/2uy
oudd60LGEhG43VBGyI4j2ADZ7vDJ8DZ9Img4hw4cvO/3UZ1vH3p7lrWRLwGVneD4y6G84NaOYSoT
VYIFIiAGvXI3OWctJv0TW03jZb5gZSfzl9YBpMcIzUwdzQsuVR9EyR3TeCqm6w5jZiZQMz8xsxOY
zDTi50AMVngJNgrnUweRbwMPiLpHrOJDOl9Vh6HD7GyO52qa0VPj6MwUJpNC5mYQS/DUJLH3zzRp
1cqN8YulTUyODBBzt4X6Ou870z2I8ZHsHJLLYNQ8jusQ6+2exJf9BfivKdAymKZiaVdodhBRAagA
jIbgzxp20lwb6Vp0jADYkQO6IpHfuoqInSJUVoE2HrpyRQ1tic2LC9p3lSHWPh2rJfL1MeVP2weW
vHp8s3ziNZ49i1q6HrR1YHGBNnt1dG2Z++gC4TdvrqNkK1eHj7ljQ/ujHx6NyPw8BFIiKPmNpKar
7P7xb/zyT9P+o7OYvzzYSUt8U+TzxytodixEfgN3CFlQMNAcMgAAAABJRU5ErkJggg=="""
            ),
        ),
    },
    "forms": {"text": "blafasel öäü"},
}

browser_test_cases["webkit3-2png1txt"] = {
    "data": b64decode(
        b"""
LS0tLS0tV2ViS2l0Rm9ybUJvdW5kYXJ5amRTRmhjQVJrOGZ5R055Ng0KQ29udGVudC1EaXNwb3Np
dGlvbjogZm9ybS1kYXRhOyBuYW1lPSJmaWxlMSI7IGZpbGVuYW1lPSJndGstYXBwbHkucG5nIg0K
Q29udGVudC1UeXBlOiBpbWFnZS9wbmcNCg0KiVBORw0KGgoAAAANSUhEUgAAABQAAAAUCAYAAACN
iR0NAAAABHNCSVQICAgIfAhkiAAAAAlwSFlzAAAN1wAADdcBQiibeAAAABl0RVh0U29mdHdhcmUA
d3d3Lmlua3NjYXBlLm9yZ5vuPBoAAANnSURBVDiNldJ9aJVVHAfw7znPuS/PvW4405WbLWfbsBuN
bramq5Tp7mLqIFPXINlwpAitaCAPjWKgBdXzR2TBpEZoadAyCVGndttCFNxqLXORK7x3y704NlzX
zfs8d89znuf0R/fKk03xHvjCOZxzPpzzO4cIIZBuC6nsGYmRrwFMWVw0hxV+PDVH0gVDKvNSRgZf
rm5+QCISOi58pY1MXhm1uHg+rPDfabqnoxJpKQ2snf/gwgKY3ut4pfodX/lTGwokRt4AgLTAkMoK
3cz7enVJg/fyTCdGE/3gwsTo+LBu2+J82qDE6IEXyrd7YvYwbpgjyPOtQHTikvhz+NKgsNGWFhhS
WU3uwqWPBx9aRwfjPTCFgXx5JY50tumWKbaFFS7uGQypLINKZH/tukb/kN6DSSOCFfO3oqu/3biZ
iH0ZVvjF1Np7AiVG31sdXO/P8GfhqtaLbE8BqOlBZ++xuMXFbudaljxBDnNJHbZlFwF407bFh6kr
hFRW7Jcztlc9Uee5HD+DaWsCTy/YgbaOvZpl2Y1hhU87QVLxvpQpMfpzfeXuZfmLA/Rw1wdaZOS3
Pm7aNQDGJUZ/qatqKs5etIj03TiKQv8aaFOWOHRm30+nm4zS229DmVs6Ulm6OW/50iD9G1Hsqnrb
t2lNwyoXYwMAPnk4N1D4aO4qEtW6wagHeZ4SfNP1mW6Zdt1c5WEE8Lll5qKCQbdiGIh/h+JlK6Wi
xcHM4z2fb9tUtkOO6hdw3Yzi2axdON33xaxuzLSGFf7HXCA1Dav+5Nn2Kyd7DyYK5bXw0QWIJM4j
7rqGmvKd8gwZw5D+I3K8jyGhmzj366lpi4uWOz0gEUIgpDKPxGjr/VlLanZubJknXLMYiH8Pjccw
K26C27Oouu8tfHysWbs6HnkxrPATdwVTLaSyzW63+8BLzzX6H1lSSrtjBzFpRPBkZi0mrk3Z7Z2t
P5xqMiruhP0PTKL5EqMnSgKr87eUvSqPGf3Ipsux53CDpie0QFjhf90NhBDiVlJ1LaqmcqXq2l/7
aU7826E94rWjQb3iXbYXgAzAC8ADwI1//zF1OkQIAUIIBSAlc6tfpkjr52XTj4SFi937eP3MmDAB
2I5YyaT63AmyuVDHmAAQt0FOzARg/aeGhBCS3EjnCBygMwKAnXL+AdDkiZ/xYgR3AAAAAElFTkSu
QmCCDQotLS0tLS1XZWJLaXRGb3JtQm91bmRhcnlqZFNGaGNBUms4ZnlHTnk2DQpDb250ZW50LURp
c3Bvc2l0aW9uOiBmb3JtLWRhdGE7IG5hbWU9ImZpbGUyIjsgZmlsZW5hbWU9Imd0ay1uby5wbmci
DQpDb250ZW50LVR5cGU6IGltYWdlL3BuZw0KDQqJUE5HDQoaCgAAAA1JSERSAAAAFAAAABQIBgAA
AI2JHQ0AAAAEc0JJVAgICAh8CGSIAAAACXBIWXMAAA3XAAAN1wFCKJt4AAAAGXRFWHRTb2Z0d2Fy
ZQB3d3cuaW5rc2NhcGUub3Jnm+48GgAAAzVJREFUOI2tlM9rG0cUxz8zu7OzsqhtyTIONDG2g9ue
UnIwFEqCwYUeTC+99u5T/4FAKKUEeuh/4FPvOZXiWw3GpRRcGjW0h1KwLLe4juOspJUlS95frwft
CkdJbh347o95bz+8mfedVSLC/zncNwUeKnVfw4YD6yncBXCgnsJeBruPRPZf952arPCBUhUL216p
tLm0vGxmq1X3rbk5AC6CgE67nTQbjTgaDHauYOtrkfYbgV8o9SHw/crKytR7d+5YDXhzc2hjEBGy
OCZutciU4s+nT68ajcYl8MlXIj+9AnygVMXA4draWqVWqaBLJcz09ChLBBGBXHEYImlK0G5zcHDQ
juF2UakuyBa2l27dmqqWywxOTpAkIWq1iILgFWVxzOXREZVymaXFxSkL2wVHFw0w1m6urq7asF7H
sZa01SINAiQIyIp7q0XaapEEAcp1CZ884Z3VVWus3Xyo1P1xlzVsvL2wYJLTUwhDdBiiHAedL1EV
+yxCJoJkGTpJkDAkOj3l5o0b5vD4eAPYd3M7rM+WSq7qdLCAOjtD+z46y1DXgJkIZNmIHUWj3E6H
melp14H1cYUZ3J31fZyTE1zA7fVw+n0cERSg8v2RUS5pPqeArNtlZmGBwqtjY+skwYig80lXBCff
5OvANFeSxzIRojge5+j8Uu9dXOD5Pt6o41jAz1W69uznMQ8wgOf79LpdNNTHwBT22r1ebDwPt0h8
DbQAFTADGGvp9PtxCntjYAa7zW43wVpca3HyZZsJaAF0C/k+4vs0wzDJYHcMfCSyHyfJzq/n50NT
raKVwhl1H3cCpAsphVut8tvz58M4SXaKn8X4pFzB1lG/P2gOBuhaDYxBJhqR5e8Yg56f53gwoNHr
Da9gq+CMz7JSauoz+HgFvr1trX+vXPZKUYSbJCMTA+K6xMYw8Dx+7Pfjw+Fw+Dt8/h38ALwQkeg6
cAaoLcLyp/BlVam1dz3PWdDaqbkjdwVpymmaZn9FUXouUn8M3zyDJvAC+PclYA6dBmpA5SO4dxM+
mIf3fVgCGMLfz+CPf+CXPfgZCIFz4ExEkpeWfH0opZzcKYUsI38nIy5D4BK4kgnAfwLblOaQdQsS
AAAAAElFTkSuQmCCDQotLS0tLS1XZWJLaXRGb3JtQm91bmRhcnlqZFNGaGNBUms4ZnlHTnk2DQpD
b250ZW50LURpc3Bvc2l0aW9uOiBmb3JtLWRhdGE7IG5hbWU9InRleHQiDQoNCnRoaXMgaXMgYW5v
dGhlciB0ZXh0IHdpdGggw7xtbMOkw7x0cw0KLS0tLS0tV2ViS2l0Rm9ybUJvdW5kYXJ5amRTRmhj
QVJrOGZ5R055Ni0tDQo="""
    ),
    "boundary": "----WebKitFormBoundaryjdSFhcARk8fyGNy6",
    "files": {
        "file1": (
            "gtk-apply.png",
            "image/png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABQAAAAUCAYAAACNiR0NAAAABHNCSVQICAgIfAhkiAAAAAlwSFlz
AAAN1wAADdcBQiibeAAAABl0RVh0U29mdHdhcmUAd3d3Lmlua3NjYXBlLm9yZ5vuPBoAAANnSURB
VDiNldJ9aJVVHAfw7znPuS/PvW4405WbLWfbsBuNbramq5Tp7mLqIFPXINlwpAitaCAPjWKgBdXz
R2TBpEZoadAyCVGndttCFNxqLXORK7x3y704NlzXzfs8d89znuf0R/fKk03xHvjCOZxzPpzzO4cI
IZBuC6nsGYmRrwFMWVw0hxV+PDVH0gVDKvNSRgZfrm5+QCISOi58pY1MXhm1uHg+rPDfabqnoxJp
KQ2snf/gwgKY3ut4pfodX/lTGwokRt4AgLTAkMoK3cz7enVJg/fyTCdGE/3gwsTo+LBu2+J82qDE
6IEXyrd7YvYwbpgjyPOtQHTikvhz+NKgsNGWFhhSWU3uwqWPBx9aRwfjPTCFgXx5JY50tumWKbaF
FS7uGQypLINKZH/tukb/kN6DSSOCFfO3oqu/3biZiH0ZVvjF1Np7AiVG31sdXO/P8GfhqtaLbE8B
qOlBZ++xuMXFbudaljxBDnNJHbZlFwF407bFh6krhFRW7Jcztlc9Uee5HD+DaWsCTy/YgbaOvZpl
2Y1hhU87QVLxvpQpMfpzfeXuZfmLA/Rw1wdaZOS3Pm7aNQDGJUZ/qatqKs5etIj03TiKQv8aaFOW
OHRm30+nm4zS229DmVs6Ulm6OW/50iD9G1Hsqnrbt2lNwyoXYwMAPnk4N1D4aO4qEtW6wagHeZ4S
fNP1mW6Zdt1c5WEE8Lll5qKCQbdiGIh/h+JlK6WixcHM4z2fb9tUtkOO6hdw3Yzi2axdON33xaxu
zLSGFf7HXCA1Dav+5Nn2Kyd7DyYK5bXw0QWIJM4j7rqGmvKd8gwZw5D+I3K8jyGhmzj366lpi4uW
Oz0gEUIgpDKPxGjr/VlLanZubJknXLMYiH8PjccwK26C27Oouu8tfHysWbs6HnkxrPATdwVTLaSy
zW63+8BLzzX6H1lSSrtjBzFpRPBkZi0mrk3Z7Z2tP5xqMiruhP0PTKL5EqMnSgKr87eUvSqPGf3I
psux53CDpie0QFjhf90NhBDiVlJ1LaqmcqXq2l/7aU7826E94rWjQb3iXbYXgAzAC8ADwI1//zF1
OkQIAUIIBSAlc6tfpkjr52XTj4SFi937eP3MmDAB2I5YyaT63AmyuVDHmAAQt0FOzARg/aeGhBCS
3EjnCBygMwKAnXL+AdDkiZ/xYgR3AAAAAElFTkSuQmCC"""
            ),
        ),
        "file2": (
            "gtk-no.png",
            "image/png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABQAAAAUCAYAAACNiR0NAAAABHNCSVQICAgIfAhkiAAAAAlwSFlz
AAAN1wAADdcBQiibeAAAABl0RVh0U29mdHdhcmUAd3d3Lmlua3NjYXBlLm9yZ5vuPBoAAAM1SURB
VDiNrZTPaxtHFMc/M7uzs7KobckyDjQxtoPbnlJyMBRKgsGFHkwvvfbuU/+BQCilBHrof+BT7zmV
4lsNxqUUXBo1tIdSsCy3uI7jrKSVJUveX68H7QpHSW4d+O6PeW8/vJn3nVUiwv853DcFHip1X8OG
A+sp3AVwoJ7CXga7j0T2X/edmqzwgVIVC9teqbS5tLxsZqtV9625OQAugoBOu500G404Ggx2rmDr
a5H2G4FfKPUh8P3KysrUe3fuWA14c3NoYxARsjgmbrXIlOLPp0+vGo3GJfDJVyI/vQJ8oFTFwOHa
2lqlVqmgSyXM9PQoSwQRgVxxGCJpStBuc3Bw0I7hdlGpLsgWtpdu3ZqqlssMTk6QJCFqtYiC4BVl
cczl0RGVcpmlxcUpC9sFRxcNMNZurq6u2rBex7GWtNUiDQIkCMiKe6tF2mqRBAHKdQmfPOGd1VVr
rN18qNT9cZc1bLy9sGCS01MIQ3QYohwHnS9RFfssQiaCZBk6SZAwJDo95eaNG+bw+HgD2HdzO6zP
lkqu6nSwgDo7Q/s+OstQ14CZCGTZiB1Fo9xOh5npadeB9XGFGdyd9X2ckxNcwO31cPp9HBEUoPL9
kVEuaT6ngKzbZWZhgcKrY2PrJMGIoPNJVwQn3+TrwDRXkscyEaI4Hufo/FLvXVzg+T7eqONYwM9V
uvbs5zEPMIDn+/S6XTTUx8AU9tq9Xmw8D7dIfA20ABUwAxhr6fT7cQp7Y2AGu81uN8FaXGtx8mWb
CWgBdAv5PuL7NMMwyWB3DHwksh8nyc6v5+dDU62ilcIZdR93AqQLKYVbrfLb8+fDOEl2ip/F+KRc
wdZRvz9oDgboWg2MQSYakeXvGIOen+d4MKDR6w2vYKvgjM+yUmrqM/h4Bb69ba1/r1z2SlGEmyQj
EwPiusTGMPA8fuz348PhcPg7fP4d/AC8EJHoOnAGqC3C8qfwZVWptXc9z1nQ2qm5I3cFacppmmZ/
RVF6LlJ/DN88gybwAvj3JWAOnQZqQOUjuHcTPpiH931YAhjC38/gj3/glz34GQiBc+BMRJKXlnx9
KKWc3CmFLCN/JyMuQ+ASuJIJwH8C25TmkHULEgAAAABJRU5ErkJggg=="""
            ),
        ),
    },
    "forms": {"text": "this is another text with ümläüts"},
}

browser_test_cases["ie6-2png1txt"] = {
    "data": b64decode(
        b"""
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS03ZDkxYjAzYTIwMTI4DQpDb250ZW50LURpc3Bv
c2l0aW9uOiBmb3JtLWRhdGE7IG5hbWU9ImZpbGUxIjsgZmlsZW5hbWU9IkM6XFB5dGhvbjI1XHd6
dGVzdFx3ZXJremV1Zy1tYWluXHRlc3RzXG11bHRpcGFydFxmaXJlZm94My0ycG5nMXR4dFxmaWxl
MS5wbmciDQpDb250ZW50LVR5cGU6IGltYWdlL3gtcG5nDQoNColQTkcNChoKAAAADUlIRFIAAAAQ
AAAAEAgGAAAAH/P/YQAAAARnQU1BAACvyDcFiukAAAAZdEVYdFNvZnR3YXJlAEFkb2JlIEltYWdl
UmVhZHlxyWU8AAABnUlEQVQ4y6VTMWvCQBS+qwEFB10KGaS1P6FDpw7SrVvzAwRRx04VCk4K6iAo
DhLXdhFcW9qhZCk4FQoW0gp2U4lQRDAUS4hJmn5Xgg2lsQ198PHu3b3vu5d3L9S2bfIf47wOer1e
wzTNtGEYBP48kUjkfsrb8BIAMb1cLovwRfi07wrYzcCr4/1/Am4FzzhzBGZeefR7E7vd7j0Iu4wY
jUYDBMfD0dBiMUQfstns3toKkHgF6EgmqqruW6bFiHcsxr70awVu63Q6NiOmUinquwfMdF1f28CV
gCRJx0jMAQ1BEFquRn7CbYVCYZVbr9dbnJMohoIh9kViu90WEW9nMpmxu4JyubyF/VEsFiNcgCPy
oyxiu7XhCPBzdU4s652VnUccbDabPLyN2C6VSmwdhFgel5DB84AJb64mEUlvmqadTKcv40gkUkUs
g1DjeZ7iRsrWgByP71T7/afxYrHIYry/eoBD9mxsaK4VRamFw2EBQknMAWGvRClNTpQJAfkCxFNg
Bmiez1ipVA4hdgQcOD/TLfylKIo3vubgL/YBnIw+ioOMLtwAAAAASUVORK5CYIINCi0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tN2Q5MWIwM2EyMDEyOA0KQ29udGVudC1EaXNwb3NpdGlvbjog
Zm9ybS1kYXRhOyBuYW1lPSJmaWxlMiI7IGZpbGVuYW1lPSJDOlxQeXRob24yNVx3enRlc3Rcd2Vy
a3pldWctbWFpblx0ZXN0c1xtdWx0aXBhcnRcZmlyZWZveDMtMnBuZzF0eHRcZmlsZTIucG5nIg0K
Q29udGVudC1UeXBlOiBpbWFnZS94LXBuZw0KDQqJUE5HDQoaCgAAAA1JSERSAAAAEAAAABAIBgAA
AB/z/2EAAAAEZ0FNQQAAr8g3BYrpAAAAGXRFWHRTb2Z0d2FyZQBBZG9iZSBJbWFnZVJlYWR5ccll
PAAAAlFJREFUGBmlwd1rzXEcwPH353d+51jO5jDZFpnnJNaiUSK5mkJKMYkUSS1RSvwDpnFBkYeY
O2p2sZRceCh5mpKnUXZssVaO2Q4Hw9nO+Z3v52O/ldoFF8vrJWbG/5CNB67uXbm65lgma3EzQBVT
xanD1FBTzDnUDHMOp8qEWPCroyN1uPVE3Rm/ZkXNqWhR3CsvYiziv7LuFHDGzwbmZTM/GavBwDyG
+eaMhm1zGavdjT2EfDMllC84DDA1nIJiqBpOFVcwXMEIPt8l+/wykeIq9pXd49XZ/Tt8zAiJJ4gZ
5gkmhqjgeYKIh4hDM9eJ9j6lomo7iVmL+dY9n+StpuO+U0fIA0wEBCIGKqBqRAwK6dvEcm+Iz1tB
5l0HMclTMqGC4smVCd/UGCECZniAiYCACOT77yM/npCYvYZcbzOx8ULPyyQDWZBcptpTdfwhIiBC
yANy6fsUvtwmMWctQx8vItGvRItLiFuGK6nlLN3X2ukVgoARIogIIRGhL3md7IebJOZuYCh1Di8a
kB+YSfphO1NqG/g4OJGQZ04JRQABRIT+5A1+pNooW7iO/KcmIjEjNzCD9KMXVGw6T1H5AkyVkK+q
/CFAV1szhe+vKchUel+fZlJZjKHMdL49S1K55QLRxDRCakbIT3X3tNSfDOrUOdQptdLE5vpLvG0+
SOeDNsZVVvO9L8WNoa30NTzGVFEl1MIwMTNGO7JnUXBoV72P53h55xo93V0/E1NKV9YebW/nL8TM
GK1uVengktnl/rIFs7Borm2wP71zfeOr9/zDb6ZFKM6WU+GQAAAAAElFTkSuQmCCDQotLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLTdkOTFiMDNhMjAxMjgNCkNvbnRlbnQtRGlzcG9zaXRpb246
IGZvcm0tZGF0YTsgbmFtZT0idGV4dCINCg0KaWU2IHN1Y2tzIDotLw0KLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS03ZDkxYjAzYTIwMTI4LS0NCg=="""
    ),
    "boundary": "---------------------------7d91b03a20128",
    "files": {
        "file1": (
            "file1.png",
            "image/x-png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0
U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAGdSURBVDjLpVMxa8JAFL6rAQUHXQoZpLU/
oUOnDtKtW/MDBFHHThUKTgrqICgOEtd2EVxb2qFkKTgVChbSCnZTiVBEMBRLiEmafleCDaWxDX3w
8e7dve+7l3cv1LZt8h/jvA56vV7DNM20YRgE/jyRSOR+ytvwEgAxvVwui/BF+LTvCtjNwKvj/X8C
bgXPOHMEZl559HsTu93uPQi7jBiNRgMEx8PR0GIxRB+y2eze2gqQeAXoSCaqqu5bpsWIdyzGvvRr
BW7rdDo2I6ZSKeq7B8x0XV/bwJWAJEnHSMwBDUEQWq5GfsJthUJhlVuv11uckyiGgiH2RWK73RYR
b2cymbG7gnK5vIX9USwWI1yAI/KjLGK7teEI8HN1TizrnZWdRxxsNps8vI3YLpVKbB2EWB6XkMHz
gAlvriYRSW+app1Mpy/jSCRSRSyDUON5nuJGytaAHI/vVPv9p/FischivL96gEP2bGxorhVFqYXD
YQFCScwBYa9EKU1OlAkB+QLEU2AGaJ7PWKlUDiF2BBw4P9Mt/KUoije+5uAv9gGcjD6Kg4wu3AAA
AABJRU5ErkJggg=="""
            ),
        ),
        "file2": (
            "file2.png",
            "image/x-png",
            b64decode(
                b"""
iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAABGdBTUEAAK/INwWK6QAAABl0RVh0
U29mdHdhcmUAQWRvYmUgSW1hZ2VSZWFkeXHJZTwAAAJRSURBVBgZpcHda81xHMDx9+d3fudYzuYw
2RaZ5yTWolEiuZpCSjGJFEktUUr8A6ZxQZGHmDtqdrGUXHgoeZqSp1F2bLFWjtkOB8PZzvmd7+dj
v5XaBRfL6yVmxv+QjQeu7l25uuZYJmtxM0AVU8Wpw9RQU8w51AxzDqfKhFjwq6Mjdbj1RN0Zv2ZF
zaloUdwrL2Is4r+y7hRwxs8G5mUzPxmrwcA8hvnmjIZtcxmr3Y09hHwzJZQvOAwwNZyCYqgaThVX
MFzBCD7fJfv8MpHiKvaV3ePV2f07fMwIiSeIGeYJJoao4HmCiIeIQzPXifY+paJqO4lZi/nWPZ/k
rabjvlNHyANMBAQiBiqgakQMCunbxHJviM9bQeZdBzHJUzKhguLJlQnf1BghAmZ4gImAgAjk++8j
P56QmL2GXG8zsfFCz8skA1mQXKbaU3X8ISIgQsgDcun7FL7cJjFnLUMfLyLRr0SLS4hbhiup5Szd
19rpFYKAESKICCERoS95neyHmyTmbmAodQ4vGpAfmEn6YTtTahv4ODiRkGdOCUUAAUSE/uQNfqTa
KFu4jvynJiIxIzcwg/SjF1RsOk9R+QJMlZCvqvwhQFdbM4XvrynIVHpfn2ZSWYyhzHS+PUtSueUC
0cQ0QmpGyE9197TUnwzq1DnUKbXSxOb6S7xtPkjngzbGVVbzvS/FjaGt9DU8xlRRJdTCMDEzRjuy
Z1FwaFe9j+d4eecaPd1dPxNTSlfWHm1v5y/EzBitblXp4JLZ5f6yBbOwaK5tsD+9c33jq/f8w2+m
RSjOllPhkAAAAABJRU5ErkJggg=="""
            ),
        ),
    },
    "forms": {"text": "ie6 sucks :-/"},
}


class TestLegacyBrowsers(PushTestBase):
    """These examples were present in very early versions of the werkzeug
    library test suite (BSD license) and are used here to show that even ancient
    browsers generate more or less compatible multippart streams. Upload- and
    text-field content was replaced with short strings to make avoid large
    binary blobs here, but other than that all payloads are byte-identical to
    the original examples."""

    def test_firefox3(self):
        self.reset(boundary="---------------------------186454651713519341951581030105")
        self.parse(
            b"-----------------------------186454651713519341951581030105\r\n",
            b'Content-Disposition: form-data; name="file1"; filename="anchor.png"\r\n',
            b"Content-Type: image/png\r\n",
            b"\r\n",
            b"[file1-data]\r\n",
            b"-----------------------------186454651713519341951581030105\r\n",
            b'Content-Disposition: form-data; name="file2"; filename="application_edit.png"\r\n',
            b"Content-Type: image/png\r\n",
            b"\r\n",
            b"[file2-data]\r\n",
            b"-----------------------------186454651713519341951581030105\r\n",
            b'Content-Disposition: form-data; name="text"\r\n',
            b"\r\n",
            b"[Text]\r\n",
            b"-----------------------------186454651713519341951581030105--\r\n",
        )
        self.assertFileSegment("file1", "anchor.png", b"[file1-data]")
        self.assertFileSegment("file2", "application_edit.png", b"[file2-data]")
        self.assertTextSegment("text", "[Text]")

    def test_opera8(self):
        self.reset(boundary="----------zEO9jQKmLc2Cq88c23Dx19")
        self.parse(
            b"------------zEO9jQKmLc2Cq88c23Dx19\r\n",
            b'Content-Disposition: form-data; name="file1"; filename="arrow_branch.png"\r\n',
            b"Content-Type: image/png\r\n",
            b"\r\n",
            b"[file1-data]\r\n",
            b"------------zEO9jQKmLc2Cq88c23Dx19\r\n",
            b'Content-Disposition: form-data; name="file2"; filename="award_star_bronze_1.png"\r\n',
            b"Content-Type: image/png\r\n",
            b"\r\n",
            b"[file2-data]\r\n",
            b"------------zEO9jQKmLc2Cq88c23Dx19\r\n",
            b'Content-Disposition: form-data; name="text"\r\n',
            b"\r\n",
            b"[Text]\r\n",
            b"------------zEO9jQKmLc2Cq88c23Dx19--\r\n",
        )
        self.assertFileSegment("file1", "arrow_branch.png", b"[file1-data]")
        self.assertFileSegment("file2", "award_star_bronze_1.png", b"[file2-data]")
        self.assertTextSegment("text", "[Text]")

    def test_webkit3(self):
        self.reset(boundary="----WebKitFormBoundaryjdSFhcARk8fyGNy6")
        self.parse(
            b"------WebKitFormBoundaryjdSFhcARk8fyGNy6\r\n",
            b'Content-Disposition: form-data; name="file1"; filename="gtk-apply.png"\r\n',
            b"Content-Type: image/png\r\n",
            b"\r\n",
            b"[file1-data]\r\n",
            b"------WebKitFormBoundaryjdSFhcARk8fyGNy6\r\n",
            b'Content-Disposition: form-data; name="file2"; filename="gtk-no.png"\r\n',
            b"Content-Type: image/png\r\n",
            b"\r\n",
            b"[file2-data]\r\n",
            b"------WebKitFormBoundaryjdSFhcARk8fyGNy6\r\n",
            b'Content-Disposition: form-data; name="text"\r\n',
            b"\r\n",
            b"[Text]\r\n",
            b"------WebKitFormBoundaryjdSFhcARk8fyGNy6--\r\n",
        )
        self.assertFileSegment("file1", "gtk-apply.png", b"[file1-data]")
        self.assertFileSegment("file2", "gtk-no.png", b"[file2-data]")
        self.assertTextSegment("text", "[Text]")

    def test_ie6(self):
        """The only interesting test of the legacy test suite because Internet
        Explorer of cause fails to follow the RFC. Who would have guessed?"""

        self.reset(boundary="---------------------------7d91b03a20128")
        self.parse(
            b"-----------------------------7d91b03a20128\r\n",
            b'Content-Disposition: form-data; name="file1"; filename="C:\\Python25\\wztest\\werkzeug-main\\tests\\multipart\\firefox3-2png1txt\\file1.png"\r\n',
            b"Content-Type: image/x-png\r\n",
            b"\r\n",
            b"[file1-data]\r\n",
            b"-----------------------------7d91b03a20128\r\n",
            b'Content-Disposition: form-data; name="file2"; filename="C:\\Python25\\wztest\\werkzeug-main\\tests\\multipart\\firefox3-2png1txt\\file2.png"\r\n',
            b"Content-Type: image/x-png\r\n",
            b"\r\n",
            b"[file2-data]\r\n",
            b"-----------------------------7d91b03a20128\r\n",
            b'Content-Disposition: form-data; name="text"\r\n',
            b"\r\n",
            b"[Text]\r\n",
            b"-----------------------------7d91b03a20128--\r\n",
        )
        self.assertFileSegment("file1", "file1.png", b"[file1-data]")
        self.assertFileSegment("file2", "file2.png", b"[file2-data]")
        self.assertTextSegment("text", "[Text]")
