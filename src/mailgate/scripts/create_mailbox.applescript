-- Creates a mailbox in an account. A path with "/" creates it inside an existing parent.
-- argv: account name, mailbox path
on run argv
	tell application "Mail"
		set a to account (item 1 of argv)
		if exists mailbox (item 2 of argv) of a then return "{\"created\": false}"
		tell a to make new mailbox with properties {name:(item 2 of argv)}
	end tell
	return "{\"created\": true}"
end run
