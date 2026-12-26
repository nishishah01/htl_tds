// Adds "Users" (admin only) and "Sign out" to the top bar
(async()=>{const r=await fetch('/api/auth/me').catch(()=>0);if(!r||!r.ok)return;const me=await r.json(),h=document.querySelector('header');
 const link=(t,u)=>Object.assign(document.createElement('a'),{textContent:t,href:u});
 const before=h.querySelector('h1').nextSibling;
 if(me.role=='admin'&&location.pathname!='/users')h.insertBefore(link('Users','/users'),before);
 const out=link('Sign out','#');out.title=`Signed in as ${me.name} (${me.role})`;
 out.onclick=async e=>{e.preventDefault();if(document.querySelector('.sheet')&&!confirm('Sign out? Anything not saved on this page will be lost.'))return;
  window.onbeforeunload=null;await fetch('/api/auth/logout',{method:'POST'});location.href='/login'};h.append(out)})();
