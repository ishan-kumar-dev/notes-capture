# Template: Study notes
Default for lectures, YouTube videos and video files.

Write the note body in this shape. Leave out any section that has nothing in the source.

```markdown
> [!summary] TL;DR
> 2 to 4 sentences: what was taught and the main conclusion.

## Key ideas
- Idea, specific and in your own words [▶ mm:ss](<url>&t=<seconds>s)

## Concepts
- **Term**: definition as taught [▶ mm:ss](...)

## How it works
Short explanation of the main mechanism or process, in order, with timestamps.

![[Attachments/<YYYY-MM-DD>-<slug>/frame-08m12s.png]]
*Diagram at [▶ mm:ss](...): what it shows, in one line*

Put each important diagram from the video right under the idea it explains (usually 3–8 per video). Describe it in words too, so the note works without the image.

## Examples
- The concrete example used, and what it shows

## Warnings and gotchas
- ...

## Review questions
- Question that checks understanding of a key idea?
  - Answer in one or two lines

## Flashcards
Term or question::Answer

## Open questions
- Things left unclear, or `[unclear at mm:ss]` passages

## Source
- <title, link, length>
```

Timestamps: for YouTube, link to the moment (`&t=<seconds>s`); for local video files, write `[mm:ss]` without a link.
Flashcards use the `question::answer` format that Obsidian spaced-repetition plugins read.
