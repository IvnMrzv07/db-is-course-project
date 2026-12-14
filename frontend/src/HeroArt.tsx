// Decorative hero illustrations (inline SVG, site palette, hidden from assistive technology).
import type {ReactElement} from 'react';
export type HeroKind = 'radar' | 'crosshair' | 'bracket' | 'pipeline' | 'cluster' | 'replica';

const C = {deep: '#254d32', mid: '#477352', soft: '#8eb16c', pale: '#c5e4a1', line: '#d3dfc6', fill: '#edf2e6', text: '#5f7650'};

function Grid({id}: {id: string}) {
  return <>
    <defs><pattern id={id} width="16" height="16" patternUnits="userSpaceOnUse">
      <path d="M16 0H0V16" fill="none" stroke={C.line} strokeWidth="0.6"/></pattern>
      <radialGradient id={id + '-fade'} cx="50%" cy="50%" r="65%"><stop offset="0" stopColor="#fff" stopOpacity="1"/><stop offset="1" stopColor="#fff" stopOpacity="0"/></radialGradient>
      <mask id={id + '-mask'}><rect width="360" height="160" fill={`url(#${id}-fade)`}/></mask></defs>
    <rect width="360" height="160" fill={`url(#${id})`} mask={`url(#${id}-mask)`}/>
  </>;
}

// Corpus: a minimap with two bomb sites and a radar sweep.
function Radar() {
  return <>
    <Grid id="hero-radar"/>
    <g fill={C.fill} stroke={C.soft} strokeWidth="1.2">
      <rect x="34" y="34" width="58" height="40" rx="4"/><rect x="92" y="48" width="66" height="14" rx="2"/>
      <rect x="158" y="30" width="44" height="52" rx="4"/><rect x="58" y="74" width="14" height="44" rx="2"/>
      <rect x="44" y="118" width="96" height="22" rx="4"/><rect x="140" y="104" width="62" height="36" rx="4"/>
    </g>
    <g fontFamily="Inter,Segoe UI,sans-serif" fontSize="17" fontWeight="800" textAnchor="middle">
      <circle cx="63" cy="54" r="14" fill={C.pale} stroke={C.mid}/><text x="63" y="60" fill={C.deep}>A</text>
      <circle cx="171" cy="122" r="14" fill={C.pale} stroke={C.mid}/><text x="171" y="128" fill={C.deep}>B</text>
    </g>
    <g transform="translate(282 80)">
      <circle r="62" fill="#fff" stroke={C.soft} strokeWidth="1.2"/>
      <circle r="42" fill="none" stroke={C.line}/><circle r="22" fill="none" stroke={C.line}/>
      <path d="M-62 0H62M0-62V62" stroke={C.line}/>
      <path d="M0 0L0 -62A62 62 0 0 1 53.7 -31Z" fill={C.soft} opacity=".28"/>
      <path d="M0 0L53.7 -31" stroke={C.mid} strokeWidth="1.6"/>
      <circle cx="26" cy="-30" r="3.5" fill={C.deep}/><circle cx="-24" cy="18" r="3" fill={C.mid}/><circle cx="12" cy="36" r="2.5" fill={C.soft}/>
      <circle r="3" fill={C.deep}/>
    </g>
  </>;
}

// Search: a crosshair locked on one of many document cards.
function Crosshair() {
  const cards = [[30, 26], [30, 70], [30, 114], [96, 48], [96, 92], [228, 26], [228, 114], [292, 70]];
  return <>
    <Grid id="hero-crosshair"/>
    <g>{cards.map(([x, y]) => <g key={`${x}-${y}`}>
      <rect x={x} y={y} width="52" height="30" rx="3" fill="#fff" stroke={C.line}/>
      <path d={`M${x + 7} ${y + 10}h30M${x + 7} ${y + 19}h20`} stroke={C.soft} strokeWidth="2" strokeLinecap="round" opacity=".7"/>
    </g>)}</g>
    <rect x="154" y="65" width="52" height="30" rx="3" fill={C.pale} stroke={C.mid}/>
    <path d="M161 75h30M161 84h20" stroke={C.deep} strokeWidth="2" strokeLinecap="round"/>
    <g stroke={C.deep} strokeWidth="2" fill="none" strokeLinecap="round">
      <circle cx="180" cy="80" r="40" stroke={C.mid} strokeWidth="1.5"/>
      <path d="M180 30v20M180 110v20M130 80h20M210 80h20"/>
    </g>
    <circle cx="180" cy="80" r="2.5" fill={C.deep}/>
  </>;
}

// Statistics: a single-elimination bracket with the winner's path highlighted.
function Bracket() {
  const slot = (x: number, y: number, win = false) =>
    <rect key={`${x}-${y}`} x={x} y={y} width="70" height="18" rx="3" fill={win ? C.pale : '#fff'} stroke={win ? C.mid : C.line}/>;
  return <>
    <Grid id="hero-bracket"/>
    <g>{[14, 42, 86, 114].map((y, i) => slot(24, y, i === 1))}{[28, 100].map((y, i) => slot(132, y, i === 0))}{slot(240, 64, true)}</g>
    <g fill="none" stroke={C.soft} strokeWidth="1.4">
      <path d="M94 23h18v28M94 51h18M112 37h20"/><path d="M94 95h18v28M94 123h18M112 109h20"/>
      <path d="M202 37h20v72M202 109h20M222 73h18"/>
    </g>
    <path d="M94 51h18v-14h20M202 37h20v36h18" fill="none" stroke={C.deep} strokeWidth="2.2"/>
    <g transform="translate(330 73)">
      <path d="M-14 -16h28v8a14 14 0 0 1-28 0z" fill={C.pale} stroke={C.deep} strokeWidth="1.6"/>
      <path d="M-14 -12h-6a6 6 0 0 0 6 10M14 -12h6a6 6 0 0 1-6 10M0 6v8M-8 16h16" fill="none" stroke={C.deep} strokeWidth="1.6" strokeLinecap="round"/>
    </g>
    <g fill={C.soft}>{[12, 20, 30, 24, 36].map((h, i) => <rect key={i} x={262 + i * 10} y={150 - h} width="6" height={h} rx="1" opacity={0.45 + i * 0.1}/>)}</g>
  </>;
}

// Imports: CSV → outbox → broker → MongoDB with batches on the wire.
function Pipeline() {
  const nodes = [[38, 'CSV', 54], [130, 'OUTBOX', 78], [222, 'MQ', 50], [314, 'DB', 56]] as const;
  return <>
    <Grid id="hero-pipeline"/>
    <path d="M38 80H314" stroke={C.soft} strokeWidth="2" strokeDasharray="5 6"/>
    <g fill={C.mid}>{[72, 80, 176, 184, 254, 262].map((x, i) => <rect key={x} x={x} y="75" width="6" height="10" rx="1.5" opacity={i % 2 ? 1 : 0.6}/>)}</g>
    {nodes.map(([x, label, w], i) => <g key={label}>
      <rect x={x - w / 2} y="60" width={w} height="40" rx="8" fill={i === 3 ? C.pale : '#fff'} stroke={i === 3 ? C.deep : C.mid} strokeWidth="1.8"/>
      <text x={x} y="85.5" textAnchor="middle" fontFamily="ui-monospace,Consolas,monospace" fontSize="15" fontWeight="800" fill={C.deep}>{label}</text>
    </g>)}
    <path d="M300 122h20M300 130h14M300 138h18" stroke={C.soft} strokeWidth="2" strokeLinecap="round"/>
    <path d="M26 34h28M26 42h20M26 50h24" stroke={C.soft} strokeWidth="2" strokeLinecap="round" opacity=".7"/>
  </>;
}

// Distributed queries: mongos fans a query out to three replicated shards.
function Cluster() {
  const shards = [70, 180, 290];
  return <>
    <Grid id="hero-cluster"/>
    <g fill="none" stroke={C.soft} strokeWidth="1.4">{shards.map(x => <path key={x} d={`M180 46C180 70 ${x} 70 ${x} 94`}/>)}</g>
    <path d="M150 12h60l14 17-14 17h-60l-14-17z" fill={C.deep}/>
    <text x="180" y="34" textAnchor="middle" fontFamily="ui-monospace,Consolas,monospace" fontSize="14" fontWeight="800" fill="#fff">mongos</text>
    {shards.map((x, i) => <g key={x}>
      <rect x={x - 46} y="94" width="92" height="38" rx="6" fill="#fff" stroke={C.soft}/>
      <circle cx={x - 24} cy="113" r="9" fill={C.mid}/><circle cx={x} cy="113" r="8" fill={C.pale} stroke={C.soft}/><circle cx={x + 24} cy="113" r="8" fill={C.pale} stroke={C.soft}/>
      <text x={x} y="153" textAnchor="middle" fontFamily="ui-monospace,Consolas,monospace" fontSize="14" fontWeight="700" fill={C.deep}>shard{i + 1}</text>
    </g>)}
  </>;
}

// Journal and cluster: a replica set heartbeat.
function Replica() {
  return <>
    <Grid id="hero-replica"/>
    <polyline points="0,112 70,112 84,112 92,90 102,134 112,100 120,112 200,112 210,112 218,94 228,128 236,112 360,112" fill="none" stroke={C.soft} strokeWidth="1.8" strokeLinejoin="round"/>
    <g fill="none" stroke={C.line} strokeWidth="1.4"><path d="M120 44L240 44M120 44L180 72M240 44L180 72"/></g>
    <circle cx="120" cy="44" r="20" fill={C.mid}/><text x="120" y="50" textAnchor="middle" fontFamily="ui-monospace,Consolas,monospace" fontSize="17" fontWeight="800" fill="#fff">P</text>
    <circle cx="240" cy="44" r="18" fill={C.pale} stroke={C.mid}/><text x="240" y="50" textAnchor="middle" fontFamily="ui-monospace,Consolas,monospace" fontSize="17" fontWeight="800" fill={C.deep}>S</text>
    <circle cx="180" cy="72" r="18" fill={C.pale} stroke={C.mid}/><text x="180" y="78" textAnchor="middle" fontFamily="ui-monospace,Consolas,monospace" fontSize="17" fontWeight="800" fill={C.deep}>S</text>
    <g stroke={C.soft} strokeWidth="2" strokeLinecap="round" opacity=".7"><path d="M290 30h44M290 40h30M290 50h38M290 60h22"/></g>
  </>;
}

const ART: Record<HeroKind, () => ReactElement> = {radar: Radar, crosshair: Crosshair, bracket: Bracket, pipeline: Pipeline, cluster: Cluster, replica: Replica};

export function HeroArt({kind}: {kind: HeroKind}) {
  const Art = ART[kind];
  return <svg className="hero-art" viewBox="0 0 360 160" aria-hidden="true" focusable="false"><Art/></svg>;
}
