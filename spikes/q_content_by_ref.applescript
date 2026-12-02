on run argv
	-- argv: account name, mailbox name, message id
	-- Mail's dictionary has a property named "message id" (the RFC header), so the "message id N" reference
	-- form does not compile inside a tell block; the raw class code avoids the clash.
	set mid to (item 3 of argv) as integer
	tell application "Mail"
		set mb to mailbox (item 2 of argv) of account (item 1 of argv)
		set m to «class mssg» id mid of mb
		set c to (content of m) as text
		return (length of c) as text
	end tell
end run
