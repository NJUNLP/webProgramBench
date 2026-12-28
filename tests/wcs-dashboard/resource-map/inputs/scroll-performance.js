async ({steps}) => {
  const board = document.querySelector('.matrix-board');
  const grid = board.querySelector('.matrix-grid');
  const input = document.querySelector('.page-number input');
  const initial = Number(input.value), canvas=grid.querySelector('canvas');
  const initialAddress=canvas?Number(canvas.dataset.start):0;
  const capacity=Number(grid.getAttribute('aria-rowcount'))*Number(grid.getAttribute('aria-colcount'));
  let added = 0, removed = 0;
  const observer = new MutationObserver(records => {
    for (const r of records) {added += r.addedNodes.length; removed += r.removedNodes.length;}
  });
  observer.observe(grid, {childList:true, subtree:true});
  const frames = [];
  let previous = performance.now();
  for (let i=0; i<steps; i++) {
    board.dispatchEvent(new WheelEvent('wheel',{deltaY:100,bubbles:true,cancelable:true}));
    await new Promise(requestAnimationFrame);
    const now = performance.now(); frames.push(now - previous); previous = now;
  }
  // Observe the terminal page after the framework has painted its latest state.
  await new Promise(requestAnimationFrame);
  await new Promise(requestAnimationFrame);
  observer.disconnect();
  const ordered = [...frames].sort((a,b)=>a-b);
  return {cells:canvas?Number(canvas.dataset.cells):grid.querySelectorAll('.matrix-cell').length,
    domCells:grid.querySelectorAll('.matrix-cell').length,
    paintedPage:canvas?initial+Math.round((Number(canvas.dataset.start)-initialAddress)/capacity):Number(input.value), added, removed,
    frameMedian:ordered[Math.floor(ordered.length/2)],frameP95:ordered[Math.floor(ordered.length*.95)],
    initial,final:Number(input.value),steps};
}
