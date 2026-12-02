-- Saves one attachment of one message to a file path chosen by mailgate (inside the policy's save folder).
-- argv: account name, mailbox path, message id, attachment name, destination file path
on run argv
	set mid to (item 3 of argv) as integer
	tell application "Mail"
		set m to «class mssg» id mid of mailbox (item 2 of argv) of account (item 1 of argv)
		set att to first mail attachment of m whose name is (item 4 of argv)
		save att in POSIX file (item 5 of argv)
	end tell
	return "{\"saved\": true}"
end run
