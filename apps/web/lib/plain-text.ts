/** One line of an old reply without its Markdown marks, for lists where it is only a reminder. */
export function plainText(markdown: string): string {
  return markdown
    .replace(/```[^\n]*\n?/g, " ")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^[ \t]*(>[ \t]?|#{1,6}[ \t]+|[-*+][ \t]+|\d+\.[ \t]+)+/gm, "")
    .replace(/^[ \t|:-]+$/gm, "")
    .replace(/\*\*|__|~~|`/g, "")
    .replace(/(^|\s)[*_]([^*_\n]+)[*_](?=\s|[.,;:!?]|$)/g, "$1$2")
    .replace(/\|/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}
