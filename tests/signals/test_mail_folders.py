"""Which folders of a mail account are read; the lists are what the two kinds of server answer."""

from sentient.signals.readers import _folders


def test_an_ordinary_account_is_read_without_bin_junk_and_drafts():
    said = [b'(\\HasNoChildren) "/" INBOX', b'(\\Sent) "/" "Sent Items"', b'(\\Trash) "/" Trash', b'(\\Junk) "/" Spam',
            b'(\\Drafts) "/" Drafts', b'(\\Noselect \\HasChildren) "/" Archive', b'(\\HasNoChildren) "/" "Archive/2026"', None]
    assert _folders(said) == ["INBOX", "Sent Items", "Archive/2026"]


def test_where_one_folder_holds_all_mail_each_mail_is_looked_at_once():
    said = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasChildren \\Noselect) "/" "[Gmail]"', b'(\\All \\HasNoChildren) "/" "[Gmail]/Alle Nachrichten"',
            b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Gesendet"', b'(\\HasNoChildren \\Important) "/" "[Gmail]/Wichtig"',
            b'(\\HasNoChildren \\Junk) "/" "[Gmail]/Spam"']
    assert _folders(said) == ["[Gmail]/Alle Nachrichten"]
