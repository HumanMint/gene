"""Bounded conversational endings, separate from commands and meme attention."""

REACTIONS = ('👍', '❤️', '😂', '😭', '😢', '🫂', '👀', '💀', '🫡')
KINDS = ('reply', 'react', 'quiet')


def validate_response(kind, reply, reaction, *, notes=()):
    """Validate intent, not authority: reactions can never double as tool calls."""
    if kind not in KINDS or not isinstance(reply, str):
        raise ValueError('Invalid response kind')
    if kind == 'reply':
        if reaction is not None or not reply.strip():
            raise ValueError('Text replies need text and no reaction')
    elif (reply or notes or
          (reaction not in REACTIONS if kind == 'react' else reaction is not None)):
        raise ValueError('Acknowledgments cannot contain text, notes, drafts or actions')
