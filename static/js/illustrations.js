const paths = {
  history:"M3 4v6h6M3.4 10a9 9 0 1 1 1.4 7M12 7v5l3.5 2",
  download:"M12 3v12M7 10l5 5 5-5M4 16v4h16v-4",
  more:"M5 12h.01M12 12h.01M19 12h.01M4 12a1 1 0 1 0 2 0a1 1 0 1 0-2 0M11 12a1 1 0 1 0 2 0a1 1 0 1 0-2 0M18 12a1 1 0 1 0 2 0a1 1 0 1 0-2 0",
  star:"M12 3L15 9L22 10L17 15L18 22L12 19L6 22L7 15L2 10L9 9Z",
  copy:"M9 9H20V21H9ZM15 6V3H4V15H6",
  tick:"M4 12L9 17L20 6",
  research:"M15 15L21 21M17 10A7 7 0 1 1 3 10A7 7 0 1 1 17 10M7 10L9 12L13 8",
  grip:"M8 5h.1M16 5h.1M8 12h.1M16 12h.1M8 19h.1M16 19h.1",
  split:"M3 4H21V20H3ZM12 4V20M15 12H19M17 10V14",
  brand:"M3 4H9C12 4 12 7 12 9V21Q9 18 3 18ZM12 9Q14 4 21 3V17Q15 17 12 21M6 8H9M6 11H9M15 9L18 7M15 12L18 10",
  expand:"M4 10V4H10M20 14V20H14M14 4H20V10M10 20H4V14M4 20L10 14M14 10L20 4",
  restore:"M4 10H10V4M20 14H14V20M10 10L4 4M14 14L20 20",
  shelf: "M3 4H7V20H3ZM10 4H13V20H10ZM16 6L19 5L22 19L19 20Z",
  book: "M2 5Q7 3 12 6Q17 3 22 5V20Q17 18 12 21Q7 18 2 20ZM12 6V21",
  chat: "M21 12A9 9 0 0 1 7.5 19.8L3 21L4.3 16.6A9 9 0 1 1 21 12ZM8 10H16M8 14H13",
  left: "M3 4H21V20H3ZM10 4V20M6 8H7M6 11H7",
  right: "M3 4H21V20H3ZM14 4V20M17 8H18M17 11H18",
  focus: "M3 9V4H8M16 4H21V9M3 15V20H8M16 20H21V15",
  settings: "M9 4L10 2H14L15 4L18 6H20L22 10L20 12L22 14L20 18H18L15 20L14 22H10L9 20L6 18H4L2 14L4 12L2 10L4 6H6ZM15.5 12A3.5 3.5 0 1 1 8.5 12A3.5 3.5 0 1 1 15.5 12",
  user:"M8 8A4 4 0 1 1 16 8A4 4 0 1 1 8 8M4 21A8 7 0 0 1 20 21",
  logout:"M10 3H4V21H10M10 12H22M17 7L22 12L17 17",
  down:"M6 9L12 15L18 9",
  plus:"M5 12H19M12 5V19",
  pin:"M14 3l7 7-3 1-4 4v4l-9-9h4l4-4zM9.5 14.5L3 21",
  graph:"M9 3h6v5H9zM2 16h6v5H2zM16 16h6v5h-6zM12 8v4M5 16v-4h14v4",
  close:"M6 6L18 18M6 18L18 6",
  import:"M3 14V20H21V14M12 15V3M6 9L12 3L18 9",
  search:"M17 10A7 7 0 1 1 3 10A7 7 0 1 1 17 10M15 15L21 21",
  bookmark:"M5 3H19V21L12 16L5 21Z",
  arrow:"M4 12H20M14 6L20 12L14 18",
  page:"M5 3H15L19 7V21H5ZM14 3V8H19M9 12H15M9 16H14",
  select:"M4 5H20V19H4ZM8 9H16M8 13H13",
  quote:"M3 12Q3 5 10 4V7Q6 8 7 12H11V20H3ZM14 12Q14 5 21 4V7Q17 8 18 12H22V20H14Z",
  save:"M5 3H19V21L12 17L5 21ZM9 10H15M12 7V13",
  new:"M19 13V20H4V5H11M10 11L18 3L21 6L13 14L9 15Z",
  send:"M12 20V4M5 11L12 4L19 11",
  trash:"M4 6H20M9 6V3H15V6M6 6L7 21H17L18 6M10 10V17M14 10V17"
};

export function icon(name) {
  return '<svg aria-hidden="true" viewBox="0 0 24 24" class="glyph"><path d="' + paths[name] + '"/></svg>';
}

export function populateIcons(root) {
  root.querySelectorAll("[data-icon]").forEach(el => {
    el.innerHTML = icon(el.dataset.icon);
    const button = el.closest("button[title]");
    if (button && !button.textContent.trim()) button.setAttribute("aria-label", button.title);
  });
}

function engraving(seed) {
  const rings = Array.from({length:14},(_,i)=>i);
  const paths = path => rings.map(i=>'<path d="'+path(i)+'"/>').join("");
  const sun = '<circle cx="28" cy="48" r="10"/>';
  const style = seed % 5;
  let foreground = "", lines;
  if (style === 0) {
    foreground = sun + '<path opacity=".25" d="M0 106L22 64L47 94L57 81L90 106V124H0Z"/>';
    lines = paths(i=>"M0 "+(89+i*3)+" L29 "+(69+i*4)+" L60 "+(100+i*2)+" L90 "+(91+i*3));
  } else if (style === 1) {
    foreground = '<circle cx="23" cy="28" r="7"/>';
    lines = paths(i=>"M"+(14+i*3)+" 124 Q"+(10+i*3)+" 55 46 "+(53+i*4)+" T100 "+(50+i*4));
  } else if (style === 2) {
    foreground = '<circle cx="30" cy="63" r="18" opacity=".5"/>';
    lines = paths(i=>"M0 "+(90+i*3)+" q18 -12 40 -3 t55 -2");
  } else if (style === 3) {
    foreground = '<path d="M19 48a12 12 0 0 0 20 11A12 12 0 1 1 19 48Z"/>';
    lines = rings.map(i=>'<ellipse cx="32" cy="115" rx="'+(18+i*3)+'" ry="'+(12+i*4)+'"/>').join("");
  } else {
    foreground = '<circle cx="22" cy="32" r="7"/>';
    lines = paths(i=>"M0 "+(59+i*4)+" Q27 "+(78+i*5)+" 53 "+(86+i*3)+" T100 "+(74+i*4));
  }
  return '<svg viewBox="0 0 90 124">'+foreground+'<g>'+lines+'</g></svg>';
}

export function cover(name) {
  let hash = 0;
  for (const ch of name) hash = (hash * 31 + ch.codePointAt(0)) >>> 0;
  const jacket = document.createElement("span");
  jacket.className = "jacket tone-" + (hash % 7);
  jacket.setAttribute("aria-hidden","true");
  jacket.innerHTML = engraving(hash) + '<b></b>';
  const title = [...name.replace(/\.[^.]+$/, "")].slice(0,8).join("");
  jacket.querySelector("b").textContent = title;
  return jacket;
}

export const landscape = `<svg aria-hidden="true" viewBox="0 0 240 118" class="landscape">
  <circle class="sun" cx="153" cy="35" r="17"/>
  <path opacity=".11" d="M6 79L42 63L65 67L104 36L130 57L142 55L153 61L188 48L235 81Z"/>
  <path opacity=".22" d="M0 84L35 74L60 76L85 58L129 75L158 62L179 64L209 74L240 84Z"/>
  <path opacity=".54" d="M22 84L72 77L91 70L121 82L169 76L182 78L192 72L227 84Z"/>
  <g fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round" stroke-linecap="round">
    <path d="M37 90H89M148 90H215M65 96H80M158 97H184M92 103H143M110 108H132"/>
    <path d="M62 37q5 -2 9 2q1 -5 8 -6M84 26q4 -2 6 2q2 -4 6 -4"/>
    <g stroke-width="2"><path fill="var(--card)" d="M85 68L108 65L120 72L138 65L155 69L150 93L127 94L120 98L110 94L90 93Z"/>
    <path fill="var(--card)" d="M87 61Q103 57 120 68Q137 57 153 61L147 88Q134 85 120 94Q106 85 93 88Z"/>
    <path d="M120 68V94M95 68Q104 67 113 72M97 75Q105 74 113 79M127 72Q136 67 145 68M127 79Q136 74 143 75"/></g>
  </g></svg>`;
