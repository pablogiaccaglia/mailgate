-- Reads one page of a mailbox for the scripting read path: messages `first` thru `last`, newest first (index 1 is
-- the newest). Every field is fetched for the whole page in one request, because one request per message is far too
-- slow. At most 50 messages are read. The answer is a JSON array with one array per message:
-- [id, RFC message id, subject, sender, date received (seconds since 1970), read, flagged, attachment count]
-- Mail refuses a range that ends past the last message, so the end is cut to the mailbox's count only when the first
-- try fails; counting a very large mailbox is slow and a full page does not need it.
-- argv: account name, mailbox path, first index, last index
use framework "Foundation"
use scripting additions

on run argv
	set firstIdx to (item 3 of argv) as integer
	set lastIdx to (item 4 of argv) as integer
	if firstIdx < 1 or lastIdx < firstIdx or lastIdx - firstIdx > 49 then error "page out of bounds" number -50
	tell application "Mail"
		set mb to mailbox (item 2 of argv) of account (item 1 of argv)
		try
			set ids to id of messages firstIdx thru lastIdx of mb
		on error number -1719
			set n to count of messages of mb
			if lastIdx > n then set lastIdx to n
			if firstIdx > lastIdx then return "[]"
			set ids to id of messages firstIdx thru lastIdx of mb
		end try
		set rid to message id of messages firstIdx thru lastIdx of mb
		set subs to subject of messages firstIdx thru lastIdx of mb
		set snd to sender of messages firstIdx thru lastIdx of mb
		set dts to date received of messages firstIdx thru lastIdx of mb
		set rs to read status of messages firstIdx thru lastIdx of mb
		set fl to flagged status of messages firstIdx thru lastIdx of mb
		set atts to mail attachments of messages firstIdx thru lastIdx of mb
	end tell
	set rows to {}
	repeat with i from 1 to count of ids
		set nsd to current application's NSDate's dateWithTimeInterval:0 sinceDate:(item i of dts)
		set end of rows to {(item i of ids), (item i of rid), (item i of subs), (item i of snd), nsd's timeIntervalSince1970(), (item i of rs) as integer, (item i of fl) as integer, count of (item i of atts)}
	end repeat
	set jd to current application's NSJSONSerialization's dataWithJSONObject:rows options:0 |error|:(missing value)
	return (current application's NSString's alloc()'s initWithData:jd encoding:(current application's NSUTF8StringEncoding)) as text
end run
