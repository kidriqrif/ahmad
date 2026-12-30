# Spec: answering buyers on Carousell (2026-12-30)

The owner sells cards on Carousell. Ahmad answers buyers in the app on their Android phone while it is plugged into the
laptop (`see.phone` and `act.phone`, [SPEC-ahmad-hands.md](SPEC-ahmad-hands.md)). Code: `ahmad/carousell.py`.

## The owner's rules
- **Selling only.** The inbox is read with its "Selling" filter on. Nothing is bought, listed or deleted.
- **Discount, only when asked:** over S$10 at most 15% off, to the nearest dollar (35 gives 30, 12 gives 10); S$10 or
  less, at most S$1 off. An offer inside that is taken as it is. The nearest dollar can be a little over 15%.
- **Interested:** ask "self collect or delivery?"
- **Self collect:** nothing goes to the buyer. The owner is asked when they are free, and their words are passed on.
- **Delivery:** the buyer is told to add all the cards they want to the cart, pay via the Buy button and choose delivery.
  If a lower price was agreed the Buy button would still charge the old one, so the buyer is told to wait and the owner
  to change it.
- **Paid:** the owner is told which cards the buyer bought, from chats that say "paid you via the 'Buy' button".
- **Anything else** (a question, a trade, a price for several cards, a buyer who pushes on after an answer) goes to the
  owner.

## How it is kept safe
- A buyer is a stranger. A model sorts what they wrote into one of six meanings and picks out the price they named. It
  writes nothing: the replies are fixed lines, and the price in them comes from `lowest()`. An offer counts only if that
  number stands in the buyer's own words.
- What was typed is read back, in the right chat, before Send is pressed, and looked for after. If it is not there the
  owner is told to check, and it is not sent a second time.
- Each message of a buyer is answered at most once, and no line is said twice while the first is still in view.
- Chats that were there when it is switched on, and messages from an earlier day, are left to the owner.

## Saying it
"Handle my Carousell" starts it, "stop handling my Carousell" ends it, "check my Carousell" looks at once. "Tell" and the
buyer's name (or "tell the buyer" when only one waits) sends the owner's own words, with no limit on them. When that
buyer has several cards open Ahmad asks which: "tell Sam card 2", then the message. What
the owner should hear is texted, wherever they are. It is said at the laptop only when texts are not set up.

## Limits
- It looks once a minute for a new notification, and every 15 minutes in any case, and only while Ahmad does nothing
  else. A look takes over the phone's screen for some seconds and ends on its home screen.
- Only the chats on the first screen of the inbox and the messages in view are read. Pictures are not seen.
- Formal offers made with the app's own offer button are not accepted or declined. A chat that shows one with no message
  is left alone.
- It depends on the names the app gives its controls (version 2.487.6). If an update changes them he stops and says so
  when asked.
