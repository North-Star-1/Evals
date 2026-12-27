// Display only measured deltas with passed controls. Missing measurements stay in the table.
export function chartSeries(cells, limit = 24) {
  const usable = cells.filter(c => c.availability === "available" &&
    c.control_passed === true && Number.isFinite(c.delta));
  usable.sort((a,b) => Math.abs(b.delta) - Math.abs(a.delta));
  const max = Math.abs(usable[0]?.delta ?? 0);
  return usable.slice(0,limit).map(cell => ({
    cell, width: max ? 99 * Math.abs(cell.delta) / max : 0
  }));
}

export function effectChart(cells, units, controls, choose) {
  const chart = document.createElement("section");
  const series = chartSeries(cells);
  if (!series.length) return chart;
  chart.className = "effect-chart";
  const heading = document.createElement("h3");
  heading.textContent = "Measured effects · " + units;
  const hint = document.createElement("p");
  hint.textContent = "Up to 24 largest absolute shifts with passed controls. Zero is centered. Select a bar to inspect its evidence.";
  chart.append(heading, hint);
  for (const {cell, width} of series) {
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-pressed","false");
    const label = document.createElement("span");
    label.textContent = cell.component + " · L" + cell.layer + " · T" + cell.token_index + " · seed " + cell.seed;
    const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
    svg.setAttribute("viewBox","0 0 200 18");
    svg.setAttribute("preserveAspectRatio","none");
    svg.setAttribute("aria-hidden","true");
    for (const [x,w,color] of [[99.5,1,"#aaa"],[cell.delta < 0 ? 100-width : 100,width,cell.delta < 0 ? "#91bcff" : "#ffc454"]]) {
      const rect = document.createElementNS(svg.namespaceURI,"rect");
      for (const [key,value] of Object.entries({x, width:w, height:14, y:2, fill:color})) rect.setAttribute(key,String(value));
      svg.append(rect);
    }
    const score = document.createElement("span");
    score.textContent = (cell.delta > 0 ? "+" : "") + Number(cell.delta.toPrecision(4));
    button.append(label,svg,score);
    button.addEventListener("click", () => choose(cell));
    controls.push([cell.cell_id,button]);
    chart.append(button);
  }
  return chart;
}
