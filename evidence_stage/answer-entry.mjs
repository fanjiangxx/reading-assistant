import {unified} from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import {createAnswerProjector} from "./answer-tree.js";
import {renderAnswer} from "./answer-render.js";

const markdown=unified().use(remarkParse).use(remarkGfm)
  .use(remarkMath,{singleDollarTextMath:false}).freeze();

export const projectAnswer=createAnswerProjector(raw=>markdown.parse(raw));

export function paintAnswer(doc,view,{entry,onCite,isCurrent}={}) {
  return renderAnswer(doc,view,{entry,onCite,isCurrent,
    loadMath:async()=>(await import("katex")).default});
}
