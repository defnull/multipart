import secrets
from collections.abc import Callable
from typing import Generic, TypeVar

from multipart import content_disposition_quote, t_ByteString, ParserStateError

R = TypeVar("R")


class BuilderStateError(ParserStateError):
    pass


class MultipartBuilder(Generic[R]):
    def __init__(
        self,
        /,
        boundary: str | None = None,
        write_func: Callable[[t_ByteString], R] = lambda x: x,
    ):
        """Create a new builder to generate browser-compatible multipart/form-data.

        All methods on this class call ``write_func`` with a single chunk of multipart
        stream data (:class:`bytes` or :class:`bytearray`) and return whatever the write
        function returns. This can be used to build all kinds of builders, including
        sans-io, blocking, buffering, streaming and async variants.

        The default ``write_func`` does nothing and just returns its input, which means
        that each builder method returns a chunk of multipart data and the caller is
        responsible for dealing with IO::

            mb = MultipartBuilder()
            def stream_request_body():
                yield mb.field("text-field", "text-value")
                yield mb.file("file-upload", "filename.txt")
                yield mb.write(b"file content")
                yield mb.end()

            requests.post(
                url="https://...",
                headers={"Content-Type": mb.content_type},
                body=stream_request_body())

        With a blocking ``write_func`` the builder can write directly to the target
        stream and you can ignore method return values::

            mb = MultipartBuilder(write_func=client_socket.sendall)
            mb.field("text-field", "text-value")
            mb.end()

        Note that an async ``write_func`` would return an awaitable, so you still need
        to `await` each builder method call.

        Non-ASCII text in field names, filenames or text field values will be encoded
        and transmitted as `utf-8`, because that's what modern browsers do. Legacy text
        escaping or encoding techniques are not supported.
        """

        self.boundary = boundary or secrets.token_hex(32)
        self._write_func = write_func
        self._parts = 0
        self._closed = False

    @property
    def content_type(self) -> str:
        """The multipart/form-data Content-Type header with boundary."""
        return f'multipart/form-data; boundary="{self.boundary}"'

    def field(self, name: str, value: str) -> R:
        """Emit a text field."""
        if self._closed:
            raise BuilderStateError("Cannot write to closed builder")
        return self._write_func(self._part_header(name) + value.encode("utf-8"))

    def file(self, name: str, filename: str, content_type: str | None = None) -> R:
        """Emit part headers for a file upload field.

        The actual file content should be emitted with additional :meth:`write` calls.
        """
        if self._closed:
            raise BuilderStateError("Cannot write to closed builder")
        return self._write_func(
            self._part_header(name, filename=filename, content_type=content_type)
        )

    def write(self, chunk: t_ByteString) -> R:
        """Emit a single chunk of body data for a file upload."""
        if self._closed:
            raise BuilderStateError("Cannot write to closed builder")
        if not self._parts:
            raise BuilderStateError("Cannot write raw data without a part header")
        return self._write_func(chunk)

    def _part_header(
        self,
        name: str,
        /,
        filename: str | None = None,
        content_type: str | None = None,
    ) -> bytes:
        header = f"\r\n--{self.boundary}" if self._parts else f"--{self.boundary}"
        header += f"\r\nContent-Disposition: form-data; name={content_disposition_quote(name)}"
        if filename is not None:
            header += f"; filename={content_disposition_quote(filename)}"

        if content_type:
            header += f"\r\nContent-Type: {content_type}"

        self._parts += 1
        return (header + "\r\n\r\n").encode("utf-8")

    def end(self) -> R:
        """Emit the final boundary to mark the end of the multipart stream."""
        if self._closed:
            raise BuilderStateError("Cannot write to closed builder")
        self._closed = True
        term = (
            f"\r\n--{self.boundary}--\r\n"
            if self._parts
            else f"--{self.boundary}--\r\n"
        )
        return self._write_func(term.encode("utf-8"))
