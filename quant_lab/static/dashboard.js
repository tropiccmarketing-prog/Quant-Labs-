/* Standalone Quant Lab dashboard. All requests are same-origin and paper only. */
(() => {
  'use strict';
  
  const find = id => document.getElementById(id);
  const escape = v => String(v ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const money = n => typeof n==='number' && Number.isFinite(n) ? new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'}).format(n) : '—';
  const pct = n => typeof n==='number' ? (n*100).toFixed(1)+'%' : '—';
  const date = ts => ts ? new Date(ts*1000).toLocaleString('en-US',{timeZone:'America/Chicago',month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}) : '—';
  let timer, enabled=false, active=true, busy=false, lastData=null, olderTrades=[];
  async function call(path,body) {
    const response=await fetch('/api'+path,{cache:'no-store',signal:AbortSignal.timeout(6000),
      ...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
    if(response.status===401){window.location.assign('/login');throw new Error('Sign in again');}
    const data=await response.json();
    if(!response.ok)throw new Error(data.error || 'Quant Lab unavailable');
    return data;
  }
  function table(headers,rows,empty) {
    return rows.length ? `<div class="ql-scroll"><table><thead><tr>${headers.map(h=>`<th>${escape(h)}</th>`).join('')}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map(c=>`<td>${escape(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>` : `<p class="ql-empty">${escape(empty)}</p>`;
  }
  function render(data) {
    lastData=data; enabled=data.enabled;
    const m=data.metrics,s=data.service,age=Date.now()/1000-(s.heartbeat||0);
    const healthy=data.readiness.ready;
    find('ql-status').textContent=healthy ? (enabled?'Paper entries enabled':'Collecting · entries paused') : 'Entries blocked · collector unavailable';
    find('ql-error').textContent=healthy?'':data.readiness.blockers.join('\n');
    find('ql-ready-note').textContent='Collection starts automatically. Paper entries require healthy BTC/ETH data; the statistical model needs 100 settled observations per asset before it can trade.';
    find('ql-toggle').textContent=enabled?'Pause paper entries':'Enable paper entries';
    find('ql-toggle').disabled=busy || (!enabled&&!healthy);
    find('ql-toggle').setAttribute('aria-pressed',String(enabled));
    const cards=[['Simulated equity',money(m.equity),'Started with '+money(m.initial_balance)],['Net P&L',money(m.net_pnl),'Realized '+money(m.realized_pnl)+' · unrealized '+money(m.unrealized_pnl)],['Available cash',money(m.cash),'Reserved risk '+money(m.reserved_risk)],['Win rate',pct(m.win_rate),m.settled_trades+' settled · '+m.open_trades+' open'],['Max drawdown',money(m.max_drawdown),'From sampled executable marks'],['Combined daily loss budget',money(m.daily_remaining),'Losses '+money(m.daily_loss)+' · limit $5']];
    find('ql-metrics').innerHTML=cards.map(([title,value,note])=>`<div class="ql-card"><span>${escape(title)}</span><strong>${escape(value)}</strong><small>${escape(note)}</small></div>`).join('');
    find('ql-markets').innerHTML=['BTC','ETH'].map(asset=>{
      const a=data.assets[asset]||{},remaining=a.close_time?Math.max(0,Math.floor((Date.parse(a.close_time)-Date.now())/1000)):null;
      return `<article class="ql-market"><h3>${asset} <small>${escape(a.state||'Waiting')}</small></h3><p>${escape(a.ticker||'No verified market yet')}</p><dl><dt>Target</dt><dd>${escape(a.target||'—')}</dd><dt>Closes in</dt><dd>${remaining===null?'—':Math.floor(remaining/60)+'m '+remaining%60+'s'}</dd><dt>YES bid / ask</dt><dd>${escape(a.yes_bid||'—')} / ${escape(a.yes_ask||'—')}</dd><dt>Quote age</dt><dd>${a.quote_at?Math.max(0,Math.round(Date.now()/1000-a.quote_at))+'s':'—'}</dd></dl><p>${escape(a.reason||'Predictions use Kalshi prices and order-book depth.')}</p></article>`;
    }).join('');
    find('ql-predictions').innerHTML=table(['Time','Asset','Model','P(YES)','Result','Decision / reason'],data.predictions.map(p=>[date(p.at),p.asset,p.model,pct(p.probability),p.result||'Pending',p.reason]),'No forecasts yet. They are recorded once per market when ten minutes remain.');
    find('ql-models').innerHTML=table(['Model','Settled forecasts','Brier ↓','Log loss ↓','Accuracy'],data.models.map(m=>[m.model,m.n,m.brier.toFixed(4),m.log_loss.toFixed(4),pct(m.accuracy)]),'Model scores appear after official settlements. Logistic regression needs 100 settled observations per asset before it can trade.');
    const known=new Set(data.history.map(t=>t.id)),history=data.history.concat(olderTrades.filter(t=>!known.has(t.id)));
    find('ql-history').innerHTML=table(['Opened','Asset','Side','Quantity','Avg price','Fees','Net P&L','State'],history.map(t=>[date(t.opened),t.asset,t.side.toUpperCase(),t.quantity,money(Number(t.fill.average_price)),money(Number(t.fill.fees)),money(t.pnl),t.state]),'No simulated trades. A forecast must pass every fee, data and risk check.');
    find('ql-history-note').textContent=`Showing ${history.length} of ${data.total_trades} trades.`;
    find('ql-history-more').hidden=history.length>=data.total_trades;
    find('ql-events').innerHTML=data.events.map(e=>`<li>${escape(date(e.at))} · ${escape(e.message)}</li>`).join('')||'<li>No service events yet.</li>';
    find('ql-mark-note').textContent=m.missing_marks.length?'Equity and P&L are unavailable while positions lack fresh executable marks.':m.drawdown_note;
    find('ql-backtests').innerHTML=table(['Run','Model','Trades','Realized P&L','Dataset'],data.backtests.map(r=>{const b=JSON.parse(r.report);return [date(r.at),b.model,b.metrics.settled_trades,money(b.metrics.realized_pnl),b.dataset_sha256.slice(0,12)];}),'No replay runs yet. Collect observations before evaluating historical execution.');
    const lab=data.research||{},strategies=lab.strategies||[];
    const researchOn=Boolean(lab.enabled);
    find('research-toggle').textContent=researchOn?'Pause research entries':'Enable research entries';
    find('research-toggle').disabled=!researchOn&&!healthy;
    find('research-toggle').dataset.enabled=String(researchOn);
    find('research-error').textContent=lab.status?.reason||(!healthy?'Live research is waiting for healthy market data.':'');
    find('research-metrics').textContent=`Research cash ${money(lab.cash)} · Equity ${money(lab.equity)} · Total net ${money(lab.net_pnl)} · Realized net ${money(lab.realized_pnl)} · Open positions ${lab.open_trades??0} · Sampled drawdown ${money(lab.max_drawdown)}`;
    find('research-strategies').innerHTML=table(['Strategy','Settled','Win rate','Net after fees','Fees','Net / trade','Realized DD','Evidence'],strategies.map(s=>[s.name,s.settled,pct(s.win_rate),money(s.net_pnl),money(s.fees),money(s.net_per_trade),money(s.realized_drawdown),s.blocker||s.evidence]),'Research supervisor is starting.');
    find('research-history').innerHTML=table(['Opened','Strategy','Asset','Side','Qty','Price','Fees','Net P&L','State'],(lab.history||[]).map(t=>[date(t.opened),t.strategy,t.asset,t.side.toUpperCase(),t.quantity,money(Number(t.fill.average_price)),money(Number(t.fill.fees)),money(t.pnl),t.state]),'No research trades yet.');
    find('research-history-note').textContent=`Latest ${lab.history?.length??0} of ${lab.total_trades??0} research trades. ${lab.missing_marks?.length?'Equity is unavailable until all positions have fresh marks.':''}`;
    find('research-note').textContent=lab.supervisor_note||'No live evidence collected.';
    find('research-patterns').innerHTML=table(['Strategy','Asset','Volatility','Spread','Samples','Average net'],(lab.patterns||[]).map(p=>[p.strategy,p.asset,p.volatility,p.spread,p.n,money(p.average_net)]),'No settled observations yet. Associations will not be presented as proven predictors.');
    find('research-decisions').innerHTML=table(['Time','Strategy','Asset','State','Reason'],(lab.recent_decisions||[]).map(d=>[date(d.at),d.strategy,d.asset,d.state,d.reason]),'No research decisions have been recorded.');
    const points=data.equity_curve;
    if(points.length>1){
      const low=Math.min(...points.map(p=>p.equity),100),high=Math.max(...points.map(p=>p.equity),100),span=Math.max(1,high-low);
      const line=points.map((p,i)=>`${(i/(points.length-1)*900).toFixed(1)},${(130-(p.equity-low)/span*110).toFixed(1)}`).join(' ');
      find('ql-curve').innerHTML=`<svg viewBox="0 0 900 160" role="img" aria-label="Simulated equity over time"><polyline points="${line}" fill="none" stroke="#7ee1ce" stroke-width="3"/></svg><p>${escape(date(points[0].at))} → ${escape(date(points[points.length-1].at))} · ${money(low)}–${money(high)}</p>`;
    }else find('ql-curve').textContent='Equity history will appear as observations accumulate.';
    find('ql-ai-note').textContent=data.predictions.some(p=>p.model.startsWith('ai:'))?'AI forecasts are comparisons only; the primary account uses the statistical model.':'AI comparisons are disabled. They require separate AI-provider setup and may incur API costs.';
  }
  async function refresh(){
    if(!active)return;
    try {render(await call('/snapshot'));}
    catch(error){find('ql-error').textContent=error.message;find('ql-status').textContent='Quant Lab unavailable';find('ql-toggle').disabled=true;find('research-toggle').disabled=true;}
    finally {clearTimeout(timer);if(active)timer=setTimeout(refresh,4000);}
  }
  find('ql-toggle').addEventListener('click',async()=>{
    busy=true;find('ql-toggle').disabled=true;
    let failure='';
    try{await call('/control',{enabled:!enabled});}
    catch(error){failure=error.message;}
    finally{busy=false;await refresh();if(failure)find('ql-error').textContent=failure;}
  });
  find('research-toggle').addEventListener('click',async()=>{
    const button=find('research-toggle');button.disabled=true;
    try{await call('/research/control',{enabled:button.dataset.enabled!=='true'});await refresh();}
    catch(error){find('research-error').textContent=error.message;}
    finally{if(lastData)button.disabled=!lastData.readiness.ready&&button.dataset.enabled!=='true';}
  });
  find('ql-refresh').addEventListener('click',refresh);
  find('ql-history-more').addEventListener('click',async()=>{
    const button=find('ql-history-more');button.disabled=true;
    try{
      const result=await call('/history?offset='+(100+olderTrades.length));
      olderTrades.push(...result.trades.map(t=>({...t,fill:JSON.parse(t.fill),pnl:t.pnl===null?null:t.pnl/1e6})));
      if(lastData)render(lastData);
    }catch(error){find('ql-error').textContent=error.message;}
    finally{button.disabled=false;}
  });
  find('ql-logout').addEventListener('click',async()=>{try{const response=await fetch('/auth/logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});if(!response.ok)throw new Error('Sign out failed');window.location.assign('/login');}catch(error){find('ql-error').textContent=error.message;}});
  refresh();
})();
