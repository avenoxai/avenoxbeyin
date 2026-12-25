"""file:// address of a local path, for SQLite and for a browser."""


def file_uri(path):
    """`path.as_uri()`, also for the long-path spelling \\\\?\\C:\\... of Windows.

    Python inside an MSIX package (the Claude desktop app) resolves the state folder to that
    spelling. Before 3.14 as_uri() turns it into file://%3F/C%3A/..., which SQLite and browsers refuse.
    """
    text = str(path)
    if text.startswith('\\\\?\\') and text[5:7] == ':\\':
        path = type(path)(text[4:])
    return path.as_uri()
