-- Shows the person a confirmation dialog in front of Mail and prints which button they chose.
-- argv: title, message text, the label of the button that confirms, seconds before giving up
on run argv
	set okLabel to item 3 of argv
	tell application "Mail"
		activate
		try
			set answer to display dialog (item 2 of argv) with title (item 1 of argv) buttons {"Cancel", okLabel} default button "Cancel" cancel button "Cancel" giving up after ((item 4 of argv) as integer) with icon caution
		on error number -128
			return "{\"choice\": \"cancel\"}"
		end try
	end tell
	if gave up of answer then return "{\"choice\": \"timeout\"}"
	if button returned of answer is okLabel then return "{\"choice\": \"confirm\"}"
	return "{\"choice\": \"cancel\"}"
end run
