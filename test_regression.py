#!/usr/bin/env python3
"""
Regresjonstest for Pizzaplanlegger sin beregningsmotor (oppskrift + tidsplan).

Hensikt: fryser dagens forventede tall for et sett faste scenarioer (alle
metoder, noen pizzatyper, noen meltyper) slik at en fremtidig kodeendring
som utilsiktet endrer et tall, blir fanget opp automatisk i stedet for at
noen må oppdage det manuelt i appen.

Bruk:
    python3 test_regression.py [sti-til-index.html]

Hvis en test feiler, sjekk om endringen var TILSIKTET (da oppdaterer du
EXPECTED under) eller en reell regresjon (da har du nettopp fanget en bug
før den nådde brukeren).

Scenarioene dekker: Standard, Poolish (romtemperatur + kjøleskap-variant),
Biga, Mania-poolish, Hurtigdeig, Kveldsdeig, og én ikke-napoletansk type
(Chicago) for å fange opp feil i type-spesifikke tabeller også.
"""
import sys, os, re, json, subprocess, time, http.server, threading, socketserver
from playwright.sync_api import sync_playwright

ANCHOR = "2026-08-01T18:00:00"  # fast, deterministisk ankertidspunkt (mode='start')

SCENARIOS = [
    {"name":"standard_napoletana", "method":"standard","type":"napoletana","mel":500,"hydro":65,"cold":48,"temp":22,"meltype":"doppio_zero"},
    {"name":"poolish_roomtemp",    "method":"poolish","type":"napoletana","mel":500,"hydro":65,"poolishCold":False,"poolishH":14,"cold":24,"temp":22,"meltype":"doppio_zero"},
    {"name":"poolish_cold",        "method":"poolish","type":"napoletana","mel":500,"hydro":65,"poolishCold":True,"poolishH":36,"cold":48,"temp":22,"meltype":"couco"},
    {"name":"poolish_cold_short",  "method":"poolish","type":"napoletana","mel":500,"hydro":65,"poolishCold":True,"poolishH":12,"cold":24,"temp":22,"meltype":"doppio_zero"},
    {"name":"poolish_cold_long",   "method":"poolish","type":"napoletana","mel":500,"hydro":65,"poolishCold":True,"poolishH":48,"cold":24,"temp":22,"meltype":"couco"},
    {"name":"biga",                "method":"biga","type":"napoletana","mel":500,"hydro":65,"bigaH":18,"cold":48,"temp":22,"meltype":"doppio_zero"},
    {"name":"mania",               "method":"mania","type":"napoletana","mel":500,"temp":22},
    {"name":"hurtig",              "method":"hurtig","type":"napoletana","mel":500,"hydro":65,"hurtigH":4,"temp":22},
    {"name":"kveld",               "method":"kveld","type":"napoletana","mel":500,"hydro":65,"kveldH":10,"temp":22},
    {"name":"chicago_biga",        "method":"biga","type":"chicago","mel":600,"hydro":60,"bigaH":18,"cold":72,"temp":22,"meltype":"vanlig_hvetemel"},
]

# Forventede tall lastes fra companion-filen baseline_results.json (samme mappe),
# ikke hardkodet her — se load_full_baseline() under.

def load_full_baseline():
    path = os.path.join(os.path.dirname(__file__), "baseline_results.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)

def run_scenario(page, sc):
    setup = "S.mode='start';"
    for k, v in sc.items():
        if k == "name":
            continue
        if isinstance(v, str):
            setup += f"S.{k}='{v}';"
        elif isinstance(v, bool):
            setup += f"S.{k}={str(v).lower()};"
        else:
            setup += f"S.{k}={v};"
    stepfn = ("hurtigSteps(anchor).steps" if sc["method"] == "hurtig"
              else "kveldSteps(anchor).steps" if sc["method"] == "kveld"
              else "rawSteps(anchor)")
    return page.evaluate(f"""(() => {{
      {setup}
      const anchor = new Date('{ANCHOR}');
      const steps = {stepfn};
      const recipe = S.method==='mania' ? maniaRecipe() : R();
      return {{
        recipe,
        firstStep: {{title: steps[0].title, iso: new Date(steps[0].at).toISOString()}},
        lastStep: {{title: steps[steps.length-1].title, iso: new Date(steps[steps.length-1].at).toISOString()}},
        stepCount: steps.length,
        stepTitles: steps.map(s=>s.title)
      }};
    }})()""")

# v0.789: de 170 atferdstestene laa i EN funksjon paa 7696 linjer. Maalt tok
# de 55,5 av suitens 79 sekunder, og det fantes ingen maate aa kjore et utvalg
# paa: en endring paa en linje i vinkekoden kostet likevel hele poolish-motoren,
# alle varsler og hele grensesnittet. Det er ikke bare ventetid - naar hver sjekk
# koster 79 sekunder samler man opp flere endringer for man tester, og da blir
# det vanskeligere aa se hva som roek.
#
# Gruppene er RENE KUTT i den eksisterende rekkefolgen - ingen test er flyttet,
# omskrevet eller omdopt. Testene deler global tilstand i nettleseren og
# nullstiller hverandre underveis, saa en delkjoring kan i prinsippet gi et
# annet svar enn en full kjoring. Det er ikke teoretisk: maalt feiler
# smartplan_filter_change_keeps_your_place_and_still_recomputes i utvalg og er
# gronn i full kjoring, fordi den arver tilstand fra en test lenger foran.
# Derfor: gruppene er for ITERASJONEN, full kjoring er PORTEN - og en
# delkjoring sier hoyt fra om at den kan bomme begge veier.
#
# Maalt gevinst: --gruppe 7 (der nye tester havner) gaar paa 28 s mot 79 s for
# full suite. Et monster som treffer flere grupper sparer mindre - gruppene
# foelger versjonshistorikken, ikke tema, fordi enhver omgruppering ville
# stokket rekkefolgen og dermed tilstanden testene deler.

def _atferd_1(page, results):
    # Bug: kryss-metode-søket (Beta-fanen) må foretrekke Kveldsdeig for et
    # stramt fredag-mål, siden ingen Poolish/Biga-kombinasjon rekker det uten
    # konflikt. Fant dette manuelt tidligere — fryser det som en ekte test nå.
    # Pinner "nå" så testen er tidsuavhengig (var flaky: resultatet avhang av
    # hvor langt unna neste fredag lå fra ekte klokke). Nå = torsdag 30. juli 2026
    # kl. 20:00; mål = fredag 31. juli 19:00 (~23t unna). Da rekker ingen fler-dagers
    # metode (Standard/Poolish/Biga trenger ≥24t → filtreres bort som ugjennomførbare),
    # og blant de som rekker vinner Kveldsdeig på lengst gjæring / null konflikt.
    r = page.evaluate("""(() => {
      const realNow = Date.now;
      Date.now = () => new Date(2026, 6, 30, 20, 0, 0).getTime();
      try {
        const anchor = new Date(2026, 6, 31, 19, 0, 0);
        const results = searchAllMethods(anchor);
        // v0.833: assert paa metodeNOEKKELEN (stabil), ikke visningsnavnet —
        // et navnebytte i METHODS skal ikke felle en test om soekerangering.
        return { topMethod: results[0].snapshot.method, topLabel: results[0].label,
                 topViolations: results[0].violations };
      } finally { Date.now = realNow; }
    })()""")
    ok = (r['topMethod'] == 'kveld' and r['topViolations'] == 0)
    results.append(('search_prefers_kveld_for_tight_friday', ok, r))

    # Bug: søket foreslo en gang oppstart FØR dagens dato (umulig å følge).
    # Sjekk at ALDRI noe forslag har startIso i fortiden.
    r2 = page.evaluate("""(() => {
      const anchor = new Date(Date.now() + 2*24*3600000);
      const results = searchAllMethods(anchor);
      const top = results[0];
      return { startIso: top.startIso, feasible: top.feasible, nowIso: new Date().toISOString() };
    })()""")
    from datetime import datetime, timezone
    start_dt = datetime.fromisoformat(r2['startIso'].replace('Z', '+00:00'))
    now_dt = datetime.fromisoformat(r2['nowIso'].replace('Z', '+00:00'))
    ok2 = (start_dt >= now_dt and r2['feasible'] is True)
    results.append(('search_never_suggests_past_start', ok2, r2))

    # v5.64: stegpunktene i wizarden skal være klikkbare BEGGE veier, ikke
    # bare tilbake til besøkte steg. Simulerer et ekte DOM-klikk på steg 3
    # sitt punkt mens man står på steg 1 — det punktet hadde tidligere ikke
    # noe onclick i det hele tatt.
    r3 = page.evaluate("""() => {
      wizGoto(1);
      const dots = document.querySelectorAll('#wiz-timeline > div > div');
      const dot3 = dots[4];
      dot3.click();
      const afterForward = window._wizStep;
      dots0 = document.querySelectorAll('#wiz-timeline > div > div');
      dots0[0].click();
      const afterBack = window._wizStep;
      return { afterForward, afterBack };
    }""")
    ok3 = (r3['afterForward'] == 3 and r3['afterBack'] == 1)
    results.append(('wizard_step_dots_clickable_both_directions', ok3, r3))

    # v5.69: ±-knapper lagt til rundt de fire Finjuster-sliderne (Mel/Hydrering/
    # Kjøleskap/Temperatur). Sjekker at et klikk på hver "+"-knapp faktisk
    # øker riktig S-verdi med riktig steg, og at sliderens egen .value følger med.
    r4 = page.evaluate("""() => {
      S.method='standard'; S.type='napoletana'; S.meltype='doppio_zero';
      S.mel=500; S.hydro=65; S.cold=48; S.temp=22;
      mobShowTab('settings'); wizGoto('finjuster');
      syncMobControls();
      const before = {mel:S.mel, hydro:S.hydro, cold:S.cold, temp:S.temp};
      stepMobSlider('mob-msl', 100, mobUMel);
      stepMobSlider('mob-hsl', 1, mobUHydro);
      stepMobSlider('mob-csl', 6, mobUCold);
      stepMobSlider('mob-tsl', 2, mobUTemp);
      const after = {mel:S.mel, hydro:S.hydro, cold:S.cold, temp:S.temp};
      const sliderVals = {
        mel: document.getElementById('mob-msl').value,
        hydro: document.getElementById('mob-hsl').value,
        cold: document.getElementById('mob-csl').value,
        temp: document.getElementById('mob-tsl').value
      };
      return {before, after, sliderVals};
    }""")
    ok4 = (
      r4['after']['mel'] == r4['before']['mel'] + 100 and
      r4['after']['hydro'] == r4['before']['hydro'] + 1 and
      r4['after']['cold'] == r4['before']['cold'] + 6 and
      r4['after']['temp'] == r4['before']['temp'] + 2 and
      int(r4['sliderVals']['mel']) == r4['after']['mel'] and
      int(r4['sliderVals']['hydro']) == r4['after']['hydro'] and
      int(r4['sliderVals']['cold']) == r4['after']['cold'] and
      int(r4['sliderVals']['temp']) == r4['after']['temp']
    )
    results.append(('finjuster_slider_step_buttons_work', ok4, r4))

    # v5.70: dynamisk "hvorfor"-boks under metodevalg-kortene skal oppdatere
    # tittel og tekst for alle seks metoder når kortet klikkes.
    r5 = page.evaluate("""() => {
      mobShowTab('settings'); wizGoto(2); mobMethodCards();
      const methods = ['standard','poolish','biga','mania','hurtig','kveld'];
      const results = {};
      methods.forEach(m => {
        S.method = m; mobMethodCards();
        results[m] = {
          title: document.getElementById('mob-method-why-title').textContent,
          text: document.getElementById('mob-method-why-text').textContent
        };
      });
      return results;
    }""")
    ok5 = all(
      r5[m]['text'] and len(r5[m]['text']) > 20 and r5[m]['title'].startswith('Hvorfor')
      for m in ['standard','poolish','biga','mania','hurtig','kveld']
    ) and len(set(r5[m]['text'] for m in r5)) == 6  # alle seks tekstene er ulike
    results.append(('method_why_box_updates_per_method', ok5, r5))

    # v5.71: kjøleskapsblokken på steg 3 skal ligge ØVERST — rett under
    # statuslinjen og FØR stegets tittel — fordi den styrer oppstartstidspunktet
    # som statuslinjen viser. Sjekker DOM-rekkefølgen direkte, at den fortsatt
    # skjules for metodene uten kjølefase, og at den fjernede Juster-teksten
    # ikke har sneket seg inn igjen.
    # v5.78: kjøleskapsblokken bor nå på steg 4 (kvalitetssjekken), fortsatt
    # rett under statuslinjen. Metodestyringen er uendret.
    r6 = page.evaluate("""() => {
      const step = document.getElementById('wiz-step-check');
      const cold = document.getElementById('mob-cold-wiz-wrap');
      const status = document.getElementById('wiz-status-check');
      const check = document.getElementById('wiz-check');
      const pos = (a,b) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING;
      mobShowTab('settings');
      const vis = {};
      ['standard','poolish','biga','mania','hurtig','kveld'].forEach(m => {
        S.method = m; wizCheckRefresh();
        vis[m] = document.getElementById('mob-cold-wiz-wrap').style.display;
      });
      return {
        coldAfterStatus: !!pos(status, cold),
        coldAfterCheck: !!pos(check, cold),
        coldInsideCheck: step.contains(cold),
        justerHintGone: !step.innerHTML.includes('Juster åpner flere valg'),
        vis
      };
    }""")
    ok6 = (
      r6['coldAfterStatus'] and r6['coldAfterCheck'] and
      r6['coldInsideCheck'] and r6['justerHintGone'] and
      all(r6['vis'][m] == 'block' for m in ('standard','poolish','biga','mania')) and
      all(r6['vis'][m] == 'none' for m in ('hurtig','kveld'))
    )
    results.append(('cold_block_sits_below_status_bar_on_check_step', ok6, r6))

    # v5.72: "Da starter du"-linjene er borte, og statuslinjen viser i stedet en
    # differansebrikke når oppstart flytter seg. Tester at brikken dukker opp med
    # riktig retning og størrelse, at den AKKUMULERER over flere raske trykk
    # (tre trykk à 6t skal gi 18 t, ikke 6 t), og at ingen av de gamle
    # preview-elementene finnes igjen i dokumentet.
    r7 = page.evaluate("""() => {
      S.method='standard'; S.type='napoletana'; S.meltype='doppio_zero';
      S.mel=500; S.hydro=65; S.cold=48; S.temp=22; S.mode='end';
      mobShowTab('settings'); wizGoto(3); mobGen();
      _startDelta = null; mobGen();
      const chip = () => {
        const el = document.querySelector('#wiz-status-check .wiz-start-delta');
        return el ? el.textContent.trim() : '';
      };
      const before = chip();
      stepColdWiz(1);
      const afterOne = chip();
      stepColdWiz(1); stepColdWiz(1);
      const afterThree = chip();
      _startDelta = null; mobGen();
      const afterReset = chip();
      stepColdWiz(-1);
      const afterDown = chip();
      return {
        before, afterOne, afterThree, afterReset, afterDown,
        oldPreviewsGone: !document.getElementById('mob-cold-start-preview')
                      && !document.getElementById('mob-p-start-preview')
                      && !document.getElementById('mob-b-start-preview'),
        updateStartPreviewGone: typeof window.updateStartPreview === 'undefined'
      };
    }""")
    # NB: lengre kjøleskapstid = TIDLIGERE oppstart, siden planen regnes bakover
    # fra spisetidspunktet (S.mode='end'). Motsatt vei for et negativt steg.
    ok7 = (
      r7['before'] == '' and
      r7['afterOne'] == '6 t tidligere' and
      r7['afterThree'] == '18 t tidligere' and
      r7['afterReset'] == '' and
      r7['afterDown'] == '6 t senere' and
      r7['oldPreviewsGone'] and r7['updateStartPreviewGone']
    )
    results.append(('start_delta_chip_accumulates_and_shows_direction', ok7, r7))

    # v5.73: varselet om opptatt tid bygger nå på brukerens egen Pizzatid fra
    # Beta-fanen i stedet for en hardkodet man-fre 08-16-regel. Tester at
    # predikatet følger timeplanen, at "Mine faste tidspunkter" bruker samme
    # kilde, og at fallbacken før timeplanen er lastet er den GAMLE regelen og
    # ikke "alt er ledig" (som ville skjult ekte konflikter ved oppstart).
    r8 = page.evaluate("""() => {
      const saved = window._pizzatidSchedule;
      const wd = [['16:00','23:30'],['06:30','08:00']];
      const we = [['06:00','23:00'], null];
      const out = {};

      window._pizzatidSchedule = null;
      out.fallbackMon14 = outsidePizzatid(14,0,1);
      out.fallbackMon18 = outsidePizzatid(18,0,1);
      out.fallbackSat14 = outsidePizzatid(14,0,6);

      window._pizzatidSchedule = {mon:wd,tue:wd,wed:wd,thu:wd,fri:wd,sat:we,sun:we};
      out.defaultMon14 = outsidePizzatid(14,0,1);
      out.defaultMon18 = outsidePizzatid(18,0,1);

      window._pizzatidSchedule = {mon:[['06:00','23:00'],null],tue:wd,wed:wd,thu:wd,fri:wd,sat:we,sun:we};
      out.customMon14 = outsidePizzatid(14,0,1);
      out.myFreeFollowsSameSource = inMyFreeWindows(14,0,1);

      out.hasBusyWindow = ACTIVE_STEP_TIME_WINDOWS.some(w => w.id === 'busy');
      out.hardcodedWorkWindowGone = !ACTIVE_STEP_TIME_WINDOWS.some(w => w.id === 'work');
      out.perUserEndpoint = loadPizzatidSchedule.toString().includes('userId=');

      window._pizzatidSchedule = saved;
      return out;
    }""")
    ok8 = (
      r8['fallbackMon14'] is True and r8['fallbackMon18'] is False and
      r8['fallbackSat14'] is False and
      r8['defaultMon14'] is True and r8['defaultMon18'] is False and
      r8['customMon14'] is False and r8['myFreeFollowsSameSource'] is True and
      r8['hasBusyWindow'] and r8['hardcodedWorkWindowGone'] and r8['perUserEndpoint']
    )
    results.append(('busy_time_warning_follows_user_pizzatid', ok8, r8))

    # v5.74: alle varsler skal ha et kryss som skjuler dem for denne gang, med
    # nøkkel på selve konflikten. Tester at krysset finnes, at et klikk skjuler
    # varselet, at et ANNET varsel ikke ble skjult samtidig, og at samme varsel
    # dukker opp igjen når konflikten endrer innhold.
    r9 = page.evaluate("""() => {
      _dismissedWarnings.clear();
      S.type='napoletana'; S.method='hurtig'; S.mel=500; S.hydro=65;
      S.hurtigH=14; S.temp=24; S.meltype='manitoba'; S.mode='start';
      mobShowTab('plan'); mobGen();
      const boxes = () => Array.from(document.querySelectorAll('#mob-plan-content .warn-dismiss-wrap'));
      const warmBox = () => boxes().find(b => b.textContent.includes('sjekk deigen underveis'));
      const meltypeBox = () => boxes().find(b => b.textContent.includes('🌾'));
      const countBefore = boxes().length;
      const btnCount = document.querySelectorAll('#mob-plan-content .warn-dismiss-btn').length;
      const hadWarm = !!warmBox(), hadMeltype = !!meltypeBox();

      warmBox().querySelector('.warn-dismiss-btn').click();
      const afterDismiss = { count: boxes().length, warm: !!warmBox(), meltype: !!meltypeBox() };

      // Endrer temperaturen: varmt-kjøkken-varselet får ny nøkkel og skal komme
      // tilbake, mens meltype-varselet (uendret nøkkel) ikke påvirkes.
      S.temp = 26; mobGen();
      const afterChange = { count: boxes().length, warm: !!warmBox(), meltype: !!meltypeBox() };

      // Skjuler det på nytt, og bekrefter at en endring som IKKE rører nøkkelen
      // lar det forbli skjult.
      warmBox().querySelector('.warn-dismiss-btn').click();
      S.mel = 600; mobGen();
      const afterUnrelatedChange = { warm: !!warmBox() };

      _dismissedWarnings.clear(); S.temp = 24; S.mel = 500; mobGen();
      return {
        countBefore, btnCount, hadWarm, hadMeltype,
        afterDismiss, afterChange, afterUnrelatedChange,
        btnPerBox: btnCount === countBefore,
        restored: boxes().length === countBefore
      };
    }""")
    ok9 = (
      r9['countBefore'] >= 2 and r9['btnPerBox'] and
      r9['hadWarm'] and r9['hadMeltype'] and
      r9['afterDismiss']['count'] == r9['countBefore'] - 1 and
      r9['afterDismiss']['warm'] is False and
      r9['afterDismiss']['meltype'] is True and
      r9['afterChange']['warm'] is True and
      r9['afterUnrelatedChange']['warm'] is False and
      r9['restored']
    )
    results.append(('all_warnings_dismissible_keyed_on_conflict', ok9, r9))

    # v5.75: varselet skal bare tilby spaker som faktisk beveger det steget som
    # kolliderer. Scenariet er Runes eget: Langtidsdeig, spis 18:00 en tirsdag
    # -> "Ta ut av kjøleskap" havner 14:00, som er låst til steketiden (taUt =
    # bake - 240). "Juster kjøleskapstid" MÅ da være borte, og i stedet skal det
    # tilbys å spise senere, med utregnet klokkeslett.
    r10 = page.evaluate("""() => {
      resetTestState();
      S.type='napoletana'; S.method='standard'; S.mel=500; S.hydro=65;
      S.cold=48; S.temp=22; S.meltype='doppio_zero'; S.mode='end';
      // v5.93: "neste tirsdag" kunne være bare 2 dager unna, og med 48t
      // kjøleskap havnet miksestarten i FORTIDEN sent på kvelden -- da
      // avviser findAnchorShift() (korrekt) alle skift, og testen feilet.
      // +9 dager (fortsatt en tirsdag) gir minst en ukes margin uansett
      // klokkeslett testen kjøres på.
      const now=new Date();
      const d=new Date(now.getFullYear(),now.getMonth(),now.getDate(),18,0,0,0);
      d.setDate(d.getDate() + ((2 - now.getDay() + 7) % 7 || 7) + 7);
      document.getElementById('mob-ed').value = fd(d);
      document.getElementById('mob-et').value = '18:00';
      mobShowTab('plan'); mobGen();
      const c = firstStepConflict(window._steps||[]);
      const anchor = mobGetAnchor('e');
      // Det fulle varselet bor nå i wizardens Sjekk; Tidsplan viser kun et
      // nedtonet merke. Rendrer sjekken og leser kortet derfra.
      wizCheckRender();
      const box = Array.from(document.querySelectorAll('#wiz-check div[style*="FAEEDA"]'))
                       .find(x => x.textContent.includes('Et steg havner'));
      const labels = box ? Array.from(box.querySelectorAll('button')).map(x=>x.textContent.trim()) : [];
      const firstStepTitle = (window._steps||[])[0] ? window._steps[0].title : '';
      return {
        conflictStep: c ? c.step.title : null,
        coldMovesConflict: c ? leverMovesStep('cold', 24, 144, c.step.title, anchor) : null,
        coldMovesFirstStep: leverMovesStep('cold', 24, 144, firstStepTitle, anchor),
        shiftMinutes: (()=>{ const sh=findAnchorShift(anchor); return sh ? sh.minutes : null; })(),
        labels,
        hasColdBtn: labels.some(l => l.includes('Juster kjøleskapstid')),
        hasShiftBtn: labels.some(l => l.startsWith('Spis ')),
        mentionsPlanGoesUp: !!box && box.textContent.includes('hele planen går opp')
      };
    }""")
    ok10 = (
      r10['conflictStep'] == 'Ta ut av kjøleskap' and
      r10['coldMovesConflict'] is False and
      r10['coldMovesFirstStep'] is True and
      r10['shiftMinutes'] == 120 and
      r10['hasColdBtn'] is False and
      r10['hasShiftBtn'] is True and
      r10['mentionsPlanGoesUp'] is True
    )
    results.append(('warning_only_offers_levers_that_move_the_step', ok10, r10))

    # v5.76: REELL BUG — varselet ble hengende med gammelt svar når pizzatiden
    # ble endret i Beta-fanen, fordi redigeringen aldri regnet planen ut på nytt.
    # Reproduserer: lag en konflikt, gjør deg ledig på nøyaktig det tidspunktet
    # via updatePizzatidPeriod (samme kall som time-inputene bruker), og krev at
    # varselet er borte UTEN et manuelt mobGen() imellom.
    r11 = page.evaluate("""() => {
      resetTestState();
      const savedSched = window._pizzatidSchedule;
      const wd=[['16:00','23:30'],['06:30','08:00']], we=[['06:00','23:00'],null];
      window._pizzatidSchedule = {mon:wd,tue:wd,wed:wd,thu:wd,fri:wd,sat:we,sun:we};
      S.type='napoletana'; S.method='standard'; S.mel=500; S.hydro=65;
      S.cold=48; S.temp=22; S.meltype='doppio_zero'; S.mode='end';
      // v5.93: samme fiks som r10 — +7 ekstra dager for margin mot at
      // miksestarten havner i fortiden sent på kvelden.
      const now=new Date();
      const d=new Date(now.getFullYear(),now.getMonth(),now.getDate(),18,0,0,0);
      d.setDate(d.getDate() + ((2 - now.getDay() + 7) % 7 || 7) + 7);
      document.getElementById('mob-ed').value = fd(d);
      document.getElementById('mob-et').value = '18:00';
      mobShowTab('plan'); mobGen();
      // Tidsplan viser nå et nedtonet «⚠ utenfor ledig tid»-merke på steget i
      // stedet for hele kortet — redigering av pizzatid skal fjerne merket live.
      const has = () => !!document.querySelector('#mob-plan-content .conflict-flag');
      const before = has();

      // Gjør tirsdag ledig fra 06:00 — samme vei som time-feltene i Beta-fanen.
      updatePizzatidPeriod('tue', 0, 0, '06:00');
      const afterEdit = has();

      // Halvferdig periode skal ikke telle som gyldig
      window._pizzatidSchedule.tue = [['16:00',''], null];
      const halfDoneCountsAsBusy = outsidePizzatid(18,0,2);

      window._pizzatidSchedule = savedSched;
      _dismissedWarnings.clear();
      return { before, afterEdit, halfDoneCountsAsBusy,
               planTabRerenders: mobShowTab.toString().includes("t==='plan'") };
    }""")
    ok11 = (
      r11['before'] is True and
      r11['afterEdit'] is False and
      r11['halfDoneCountsAsBusy'] is True and
      r11['planTabRerenders'] is True
    )
    results.append(('pizzatid_edit_refreshes_warning_immediately', ok11, r11))

    # v5.77: hoppene fra varslene skal ikke lenger være enveisdører. Tester at
    # returlinjen dukker opp der du LANDER (ikke der du kom fra), at den svarer
    # live mens du redigerer, at den tar deg tilbake til riktig fane, og at den
    # ikke vises hvis du åpner Beta-fanen på eget initiativ.
    r12 = page.evaluate("""() => {
      const bar = () => document.getElementById('mob-return-bar');
      const shown = () => bar().classList.contains('on');
      const status = () => bar().textContent;

      _returnTo = null;
      const wd = [['16:00','23:30'],['06:30','08:00']];
      const we = [['06:00','23:00'], null];
      window._pizzatidSchedule = {mon:wd,tue:wd,wed:wd,thu:wd,fri:wd,sat:we,sun:we};

      // Åpner Beta-fanen selv: ingen returlinje.
      mobShowTab('beta');
      const selfOpened = shown();

      // v0.799: «Naar er du ledig?» er en egen boks nå, ikke en fane du sendes
      // til. Da er halve v5.77-mekanismen ikke lenger relevant - du forlot aldri
      // skjermen din, saa «← Tilbake til tidsplanen» ville vaert en knapp uten
      // sted aa gaa. Den VERDIFULLE halvdelen staar igjen og er flyttet inn i
      // boksen: den svarer MENS du redigerer, og aa lukke boksen er returen.
      mobShowTab('plan');
      const onOriginBefore = shown();
      openPizzatidFromWarning();
      const stod = document.getElementById('pizzatid-modal').style.display;
      const st = () => (document.getElementById('pizzatid-status')||{}).textContent||'';
      const etterHopp = { aapen: stod, tekst: st(), fane:
        MOB_TABS.find(id => document.getElementById('mob-'+id).classList.contains('active')) };

      // Redigerer pizzatiden saa konflikten forsvinner: svaret i boksen skal snu
      // til gront uten at vi bytter skjerm.
      const allDay = [['00:00','23:59'], null];
      window._pizzatidSchedule = {mon:allDay,tue:allDay,wed:allDay,thu:allDay,fri:allDay,sat:allDay,sun:allDay};
      pizzatidChanged();
      const etterFiks = { tekst: st() };

      closePizzatidModal();
      const etterLukk = { aapen: document.getElementById('pizzatid-modal').style.display,
                          fane: MOB_TABS.find(id => document.getElementById('mob-'+id).classList.contains('active')),
                          linje: shown(), spor: !!_returnTo };

      _returnTo = null; renderReturnBar();
      return {
        selfOpened, onOriginBefore, etterHopp, etterFiks, etterLukk,
        sierProblemet: /ikke ligger|utenfor|fortsatt/i.test(etterHopp.tekst),
        loestErGront: etterFiks.tekst.includes('Alle steg ligger')
      };
    }""")
    ok12 = (
      r12['selfOpened'] is False and
      r12['onOriginBefore'] is False and
      # Boksen aapner, og du blir staaende paa skjermen du var paa.
      r12['etterHopp']['aapen'] == 'flex' and r12['etterHopp']['fane'] == 'plan' and
      r12['sierProblemet'] and
      # Den svarer live mens du redigerer.
      r12['loestErGront'] and
      # Aa lukke er returen - ingen returlinje blir haengende igjen.
      r12['etterLukk']['aapen'] == 'none' and r12['etterLukk']['fane'] == 'plan' and
      r12['etterLukk']['linje'] is False and r12['etterLukk']['spor'] is False
    )
    results.append(('warning_jump_to_free_time_answers_while_you_edit', ok12, r12))

    # v5.78: wizarden har fire steg. "Når" og antall bor på steg 1 sammen med
    # pizzatypen, Finjuster er et nummerert steg, og steg 4 er kvalitetssjekken
    # som også svarer GRØNT når alt går opp — det siste er det eneste helt nye.
    r13 = page.evaluate("""() => {
      const step1 = document.getElementById('wiz-step-1');
      const step4 = document.getElementById('wiz-step-check');
      mobShowTab('settings');

      wizGoto(1);
      const seq = [];
      for (let i = 0; i < 2; i++) { wizNext(); seq.push(window._wizStep); }
      wizNext();
      const stopsAtLast = window._wizStep;
      for (let i = 0; i < 2; i++) wizBack();
      wizBack();
      const stopsAt1 = window._wizStep;

      // v5.81: Finjuster er ute av nummereringen. Den kan fortsatt vises, men
      // både Neste og Tilbake derfra leder til sjekken.
      wizGoto('finjuster');
      const finjusterShown = document.getElementById('wiz-finjuster').style.display;
      const finjusterNotNumbered = window._wizStep;
      wizNext();
      const outOfFinjuster = window._wizStep;

      // Ingen konflikt -> grønn bekreftelse.
      // Couco tåler 16-54t gjæring og 60-80% hydrering, så dette er et reelt
      // rent utgangspunkt — Doppio Zero stopper på 24t og ville selv utløst
      // meltype-varselet ved 48t kjøleskap.
      resetTestState();
      S.method='standard'; S.type='napoletana'; S.cold=48; S.mode='end';
      S.meltype='couco'; S.hydro=65;
      // v5.93: denne satte ALDRI eat-datoen selv — den arvet ambient
      // mob-ed/mob-et fra en TIDLIGERE test i samme kjøring. Søker nå etter
      // et faktisk konfliktfritt tidspunkt (se setCleanFutureEatDate).
      setCleanFutureEatDate(10);
      const allDay = [['00:00','23:59'], null];
      window._pizzatidSchedule = {mon:allDay,tue:allDay,wed:allDay,thu:allDay,fri:allDay,sat:allDay,sun:allDay};
      wizGoto(3);
      const okText = document.getElementById('wiz-check').textContent;

      // Konflikt -> sjekken skal IKKE si at planen holder.
      const none = [['12:00','12:01'], null];
      window._pizzatidSchedule = {mon:none,tue:none,wed:none,thu:none,fri:none,sat:none,sun:none};
      _dismissedWarnings.clear();
      wizCheckRefresh();
      const badText = document.getElementById('wiz-check').textContent;

      window._pizzatidSchedule = {mon:allDay,tue:allDay,wed:allDay,thu:allDay,fri:allDay,sat:allDay,sun:allDay};
      return {
        stepCount: WIZ_STEPS.length,
        seq, stopsAtLast, stopsAt1,
        finjusterShown, finjusterNotNumbered, outOfFinjuster,
        // v5.82: spørsmålsoverskriften er eneste etikett — blokken under skal
        // ikke gjenta den. Teller forekomster i begge modus.
        whenLabelOnceStart: (() => {
          mobSetMode('start');
          return (step1.textContent.match(/Du begynner nå/g) || []).length;
        })(),
        whenLabelOnceEnd: (() => {
          mobSetMode('end');
          return (step1.textContent.match(/Når vil du spise\?/g) || []).length
               + (step1.textContent.match(/Når vil du ha pizzaen ferdig\?/g) || []).length;
        })(),
        step1HasType: !!step1.querySelector('#mob-gtype'),
        step1HasCount: !!step1.querySelector('#mob-pcount-disp'),
        step1HasWhen: !!step1.querySelector('#mob-be'),
        checkHasVerdict: !!step4.querySelector('#wiz-check'),
        checkHasCold: !!step4.querySelector('#mob-cold-wiz-wrap'),
        okIsGreen: okText.includes('Planen holder'),
        badIsNotGreen: !badText.includes('Planen holder') && badText.trim().length > 0
      };
    }""")
    ok13 = (
      r13['stepCount'] == 3 and r13['seq'] == [2, 3] and
      r13['stopsAtLast'] == 3 and r13['stopsAt1'] == 1 and
      r13['finjusterShown'] == 'block' and
      r13['finjusterNotNumbered'] == 'finjuster' and
      r13['outOfFinjuster'] == 3 and
      r13['whenLabelOnceStart'] == 1 and r13['whenLabelOnceEnd'] == 1 and
      r13['step1HasType'] and r13['step1HasCount'] and r13['step1HasWhen'] and
      r13['checkHasVerdict'] and r13['checkHasCold'] and
      r13['okIsGreen'] and r13['badIsNotGreen']
    )
    results.append(('wizard_has_three_steps_with_quality_check', ok13, r13))

    # v5.78: swipe navigerer mellom stegene, men må IKKE utløses av et dra på en
    # slider (Finjuster har fire), av et vertikalt dra, eller av et dra fra
    # skjermkanten (iOS sin egen tilbake-gestikk).
    r14 = page.evaluate("""() => {
      const scr = document.getElementById('mob-settings');
      const swipe = (target, x0, y0, x1, y1) => {
        const mk = (x, y) => new Touch({identifier: 1, target, clientX: x, clientY: y});
        target.dispatchEvent(new TouchEvent('touchstart', {bubbles: true, touches: [mk(x0, y0)], changedTouches: [mk(x0, y0)]}));
        target.dispatchEvent(new TouchEvent('touchend', {bubbles: true, touches: [], changedTouches: [mk(x1, y1)]}));
        return window._wizStep;
      };
      mobShowTab('settings');

      wizGoto(2);
      const leftFromTwo = swipe(scr, 250, 300, 100, 305);
      const rightFromThree = swipe(scr, 150, 300, 300, 295);

      wizGoto(2);
      const vertical = swipe(scr, 250, 200, 235, 400);
      const fromEdge = swipe(scr, 8, 300, 200, 300);
      const tooShort = swipe(scr, 250, 300, 220, 300);

      // Dra som starter i en Finjuster-slider skal ikke bytte steg.
      wizGoto('finjuster');
      const slider = document.getElementById('mob-hsl') || document.querySelector('#wiz-finjuster input[type=range]');
      const onSlider = slider ? swipe(slider, 250, 300, 100, 302) : null;

      wizGoto(1);
      const atOne = swipe(scr, 150, 300, 300, 300);

      return {leftFromTwo, rightFromThree, vertical, fromEdge, tooShort, onSlider, atOne, hasSlider: !!slider};
    }""")
    ok14 = (
      r14['hasSlider'] and
      r14['leftFromTwo'] == 3 and r14['rightFromThree'] == 2 and
      r14['vertical'] == 2 and r14['fromEdge'] == 2 and r14['tooShort'] == 2 and
      r14['onSlider'] == 'finjuster' and r14['atOne'] == 1
    )
    results.append(('wizard_swipe_navigates_without_hijacking_sliders', ok14, r14))

    # v5.80: kvalitetssjekken dekker nå både tid og deig. Tester at et
    # meltype-problem faktisk dukker opp på steg 4, at telleren stemmer med
    # antall bokser, og at et varsel som er skjult med krysset i Steg-fanen
    # likevel VISES i sjekken — der har man nettopp bedt om dommen.
    r15 = page.evaluate("""() => {
      const check = () => document.getElementById('wiz-check');
      const boxes = () => check().querySelectorAll('div[style*="FAEEDA"]').length;
      mobShowTab('settings');

      // Rent utgangspunkt: mel som passer til gjæringstiden.
      resetTestState();
      // v5.93: allDay må settes ETTER resetTestState() — den nullstiller
      // _pizzatidSchedule til default ukedag/helg-oppsettet, som ellers
      // uten varsel overskriver denne testens tiltenkte "alt ledig".
      const allDay = [['00:00','23:59'], null];
      window._pizzatidSchedule = {mon:allDay,tue:allDay,wed:allDay,thu:allDay,fri:allDay,sat:allDay,sun:allDay};
      S.type='napoletana'; S.method='standard'; S.mode='end';
      S.mel=500; S.hydro=65; S.cold=48; S.temp=22; S.meltype='couco';
      // v5.93: som r13 — satte aldri sin egen dato, arvet ambient tilstand.
      setCleanFutureEatDate(10);
      wizGoto(3);
      const cleanText = check().textContent;

      // Mel som ikke tåler gjæringstiden -> skal dukke opp i sjekken.
      S.meltype='vanlig_hvetemel'; S.cold=96;
      // Steketid 10 doegn fram, saa v5.84-varselet om passert oppstart ikke
      // blander seg inn — denne testen handler om deig, ikke tid.
      const far = new Date(Date.now() + 10*24*3600000);
      const fp2 = n => String(n).padStart(2,'0');
      document.getElementById('mob-ed').value = far.getFullYear()+'-'+fp2(far.getMonth()+1)+'-'+fp2(far.getDate());
      document.getElementById('mob-et').value = '18:00';
      wizCheckRefresh();
      const dirtyText = check().textContent;
      const dirtyBoxes = boxes();

      // Skjul det i Steg-fanen; sjekken skal fortsatt vise det.
      mobShowTab('plan'); mobGen();
      const btn = document.querySelector('#mob-plan-content .warn-dismiss-btn');
      if (btn) btn.click();
      const hiddenInPlan = !document.querySelector('#mob-plan-content .warn-dismiss-wrap');
      mobShowTab('settings'); wizGoto(3);
      const stillInCheck = check().textContent.includes('ting å se på') || check().textContent.includes('Én ting');

      _dismissedWarnings.clear();
      S.meltype='couco'; S.cold=48;
      return {
        cleanIsGreen: cleanText.includes('Planen holder'),
        dirtyMentionsFlour: dirtyText.includes('🌾') || dirtyText.includes('gjæret'),
        dirtyHasCount: /ting å se på|Én ting/.test(dirtyText),
        dirtyBoxes, hiddenInPlan, stillInCheck,
        noCrossInCheck: check().querySelectorAll('.warn-dismiss-btn').length === 0
      };
    }""")
    ok15 = (
      r15['cleanIsGreen'] and r15['dirtyMentionsFlour'] and
      r15['dirtyHasCount'] and r15['dirtyBoxes'] >= 1 and
      r15['hiddenInPlan'] and r15['stillInCheck'] and r15['noCrossInCheck']
    )
    results.append(('quality_check_covers_dough_and_ignores_dismissals', ok15, r15))

    # v5.83: "Tidligst mulig" og metodekortenes passform hentes naa fra den ekte
    # stegbyggeren i stedet for en haandskrevet formel som manglet Kveldsdeig og
    # Mania (begge ga 0 -> "klar umiddelbart" og "passer godt" uansett). Tester
    # at alle seks metoder gir en tid i fremtiden, at Kveldsdeig IKKE lenger
    # sier "passer godt" naar man vil spise om en time, at hodet paa steg 1
    # oppdateres VED selve trykket (v5.78-buggen fra skjermbildet), og at de
    # doede datofeltene paa naa-grenen er borte.
    r16 = page.evaluate('''() => {
      const now = Date.now();
      const perMethod = {};
      ['standard','poolish','biga','mania','hurtig','kveld'].forEach(m => {
        const at = earliestBakeAt(m);
        perMethod[m] = at ? Math.round((at.getTime() - now) / 60000) : null;
      });

      S.type='napoletana'; S.mode='end';
      // Fire timer fram: nok for en 2-timers hurtigdeig, haaploest for Kveldsdeig
      // (12t kjoleskap + temperering) — saa de to notatene skal peke hver sin vei.
      const soon = new Date(now + 4*60*60000);
      const p2 = n => String(n).padStart(2,'0');
      document.getElementById('mob-ed').value =
        soon.getFullYear()+'-'+p2(soon.getMonth()+1)+'-'+p2(soon.getDate());
      document.getElementById('mob-et').value = p2(soon.getHours())+':'+p2(soon.getMinutes());
      const kveldNote = methodFitNote('kveld');
      S.hurtigH = 2; S.temp = 22; // ikke arv 14t fra varmt-kjokken-testen
      const hurtigNote = methodFitNote('hurtig');

      mobShowTab('settings'); wizGoto(1);
      mobSetMode('end');
      const lblEnd = document.getElementById('wiz-step1-when-lbl').textContent;
      mobSetMode('start');
      const lblStart = document.getElementById('wiz-step1-when-lbl').textContent;
      mobSetMode('end');

      return {
        perMethod,
        allPositive: Object.values(perMethod).every(v => v !== null && v > 0),
        kveldSaysNo: !!(kveldNote && kveldNote.dim && kveldNote.txt.includes('rekker ikke')),
        hurtigFits: !!(hurtigNote && !hurtigNote.dim),
        headerFollowsToggle: lblEnd === 'Når vil du spise?' && lblStart === 'Du begynner nå',
        deadFieldsGone: !document.getElementById('mob-sd') && !document.getElementById('mob-st')
      };
    }''')
    ok16 = (
      r16['allPositive'] and r16['kveldSaysNo'] and r16['hurtigFits'] and
      r16['headerFollowsToggle'] and r16['deadFieldsGone']
    )
    results.append(('earliest_time_comes_from_step_builder_for_all_methods', ok16, r16))

    # v5.84: bakoverplanlegging kunne gi oppstart i FORTIDEN uten et ord —
    # Runes skjermbilder: spise i morgen 18:00 gir oppstart i gaar 16:15, mens
    # hintet samtidig sier tidligst mulig 20:54. Beta-soket fikk sperren i
    # v5.52; wizardveien faar den naa. Tester at sjekken flagger det, at
    # ett-trykks-knappen flytter steketiden til noe gjennomfoerbart, og at
    # varselet forsvinner etterpaa. Og at en romslig plan IKKE flagges.
    r17 = page.evaluate('''() => {
      const allDay = [['00:00','23:59'], null];
      window._pizzatidSchedule = {mon:allDay,tue:allDay,wed:allDay,thu:allDay,fri:allDay,sat:allDay,sun:allDay};
      _dismissedWarnings.clear();
      S.type='napoletana'; S.method='standard'; S.mode='end';
      S.mel=500; S.hydro=65; S.cold=24; S.temp=22; S.meltype='doppio_zero';
      const p2 = n => String(n).padStart(2,'0');
      const setEat = d => {
        document.getElementById('mob-ed').value = d.getFullYear()+'-'+p2(d.getMonth()+1)+'-'+p2(d.getDate());
        document.getElementById('mob-et').value = p2(d.getHours())+':'+p2(d.getMinutes());
      };

      // Spise om 2 timer med en ~26-timers metode -> oppstart ~24t i fortiden.
      setEat(new Date(Date.now() + 2*3600000));
      mobShowTab('settings'); wizGoto(3); mobGen();
      const check = document.getElementById('wiz-check');
      const flagged = check.textContent.includes('Oppstarten har allerede passert');
      const btn = Array.from(check.querySelectorAll('button')).find(b => b.textContent.includes('i stedet'));

      let afterClick = null, eatMovedToFuture = null;
      if (btn) {
        btn.click();
        afterClick = !document.getElementById('wiz-check').textContent.includes('Oppstarten har allerede passert');
        const dv = document.getElementById('mob-ed').value, tv = document.getElementById('mob-et').value;
        eatMovedToFuture = new Date(dv+'T'+tv).getTime() > Date.now();
      }

      // Romslig plan (3 doegn fram) skal IKKE flagges.
      setEat(new Date(Date.now() + 72*3600000));
      mobGen();
      const roomyClean = !document.getElementById('wiz-check').textContent.includes('Oppstarten har allerede passert');

      return {flagged, hasBtn: !!btn, afterClick, eatMovedToFuture, roomyClean};
    }''')
    ok17 = (
      r17['flagged'] and r17['hasBtn'] and
      r17['afterClick'] is True and r17['eatMovedToFuture'] is True and
      r17['roomyClean']
    )
    results.append(('backward_plan_flags_start_in_the_past_with_fix', ok17, r17))

    # v5.86: Rune paapekte at "Steketidspunkt" (fritt soek) og "Populaere
    # tidspunkt for pizza" i Beta-fanen var to helt uavhengige soek som ikke
    # hang sammen — standardverdien i det frie soeket kunne vaere et tidspunkt
    # som alt hadde passert, og de faste tidspunktene skrev til en helt annen
    # boks. Tester at (1) standarddatoen alltid er i fremtiden selv naar
    # klokken 19:00 alt er passert i dag, og (2) et klikk paa et populaert
    # tidspunkt fyller DE SAMME feltene og skriver til DET SAMME resultatfeltet
    # som det frie soeket bruker.
    r18 = page.evaluate('''() => {
      const dEl=document.getElementById('mob-beta-ed'), tEl=document.getElementById('mob-beta-et');
      dEl.value='';
      mobShowTab('beta');
      const defaultDate = dEl.value;
      const defaultIsFuture = new Date(defaultDate+'T19:00').getTime() > Date.now();

      const shortcuts = Array.from(document.querySelectorAll('#mob-beta-faste button'));
      const firstLabel = shortcuts.length ? shortcuts[0].textContent : null;
      // Sett sentinel-verdier først, så vi robust ser at KLIKKET skriver til begge
      // felt — uavhengig av om standarddatoen tilfeldigvis er lik snarveiens dato
      // (skjer når i dag er torsdag og kl. 19 er passert → begge blir «fredag 19:00»).
      dEl.value='2000-01-01'; tEl.value='03:00';
      if (shortcuts.length) shortcuts[0].click();
      const resultText = document.getElementById('mob-beta-result').textContent;
      const fieldsUpdated = dEl.value !== '2000-01-01' && tEl.value !== '03:00';

      return {
        shortcutCount: shortcuts.length,
        firstLabel, defaultDate, defaultIsFuture,
        resultHasContent: resultText.trim().length > 0,
        fieldsUpdated
      };
    }''')
    ok18 = (
      r18['shortcutCount'] == 5 and r18['defaultIsFuture'] and
      r18['resultHasContent'] and r18['fieldsUpdated']
    )
    results.append(('beta_shortcuts_share_one_search_with_feasible_default', ok18, r18))

    # v5.87: Rune meldte at "passer godt"-teksten under metodekortene var
    # ustabil — "helt borte og kommer og gaar litt". Rotaarsak: (1)
    # syncMobControls() kalte mobMethodCards() FOeR mob-ed/mob-et fikk sine
    # standardverdier, saa foerste rendring alltid manglet fit-tekst, og (2)
    # wizGoto() hadde ingen oppfrisking for aa komme inn paa Metode-steget
    # (steg 1 og 3 hadde det), saa kortene viste alltid resultatet fra forrige
    # gang NOEN klikket et kort — ikke det som stemte med gjeldende dato.
    # Tester at kortene oppdateres LIVE naar man setter en ny dato paa steg 1
    # og navigerer til steg 2, UTEN aa klikke noe kort manuelt.
    r19 = page.evaluate('''() => {
      const allDay = [['00:00','23:59'], null];
      window._pizzatidSchedule = {mon:allDay,tue:allDay,wed:allDay,thu:allDay,fri:allDay,sat:allDay,sun:allDay};
      mobShowTab('settings');
      // Eksplisitt tilstand -- flere tester deler S, og denne skal ikke arve
      // f.eks. en lang S.cold fra en tidligere test.
      S.type='napoletana'; S.method='standard'; S.mel=500; S.hydro=65;
      S.cold=24; S.poolishH=14; S.poolishCold=false; S.temp=22; S.meltype='couco';
      const p2 = n => String(n).padStart(2,'0');
      const setEat = h => {
        const d = new Date(Date.now() + h*3600000);
        document.getElementById('mob-ed').value = d.getFullYear()+'-'+p2(d.getMonth()+1)+'-'+p2(d.getDate());
        document.getElementById('mob-et').value = p2(d.getHours())+':'+p2(d.getMinutes());
      };
      const poolishText = () => Array.from(document.querySelectorAll('#mob-gmet > div'))
        .find(c => c.textContent.includes('Poolish')).textContent;

      // Rikelig med tid: Poolish skal passe.
      wizGoto(1); setEat(72); mobSetMode('end'); wizGoto(2);
      const roomy = poolishText();

      // Knapt med tid: Poolish skal IKKE lenger si "passer godt", uten at
      // noe kort er klikket mellom de to maalingene.
      wizGoto(1); setEat(3); wizGoto(2);
      const tight = poolishText();

      return {
        roomySaysFits: roomy.includes('passer godt'),
        tightSaysNo: tight.includes('rekker ikke'),
        actuallyDiffered: roomy !== tight
      };
    }''')
    ok19 = r19['roomySaysFits'] and r19['tightSaysNo'] and r19['actuallyDiffered']
    results.append(('method_cards_refresh_live_when_entering_metode_step', ok19, r19))

    # v5.89: "Steg" (fanenavn) og "Holder?" (wizardstegets korte etikett) var
    # for generiske til å skille seg fra naboene sine ("Planlegging" vs "Steg",
    # og en spørsmålsetikett alene blant to substantiv-etiketter). Fryser de
    # nye navnene "Tidsplan" og "Sjekk" + at knappene som pekte til fanen
    # fulgte med, så en fremtidig endring ikke sniker de gamle navnene tilbake.
    r20 = page.evaluate("""() => {
      return {
        tabLabel: document.getElementById('mob-tab-plan').textContent.trim(),
        wizStepLabel: WIZ_STEPS.find(s => s.id === 3).label,
        finishBtnText: document.querySelector('#wiz-step-check button[onclick="wizFinish()"]')?.textContent || '',
        finjusterBackText: document.getElementById('wiz-finjuster-back-to-plan')?.textContent || ''
      };
    }""")
    ok20 = (
      r20['tabLabel'] == '📅Tidsplan' and
      r20['wizStepLabel'] == 'Sjekk' and
      'tidsplanen' in r20['finishBtnText'].lower() and
      'tidsplanen' in r20['finjusterBackText'].lower()
    )
    results.append(('tab_and_wizard_step_have_clearer_names', ok20, r20))

    # v6.21: Inngangs-gaffelen (Smart-plan vs. velg selv). Ved friskt oppstart
    # UTEN gjenopprettet oppsett møter man gaffelen (steg 0), ikke steg 1 direkte.
    # Dette er IKKE den fjernede v5.90 «Hei igjen»-skjermen: begge dører bevarer
    # full flyt (Dør B går gjennom HELE wizarden inkl. sjekken), og wiz-returning
    # finnes fortsatt ikke. Testen vokter: (a) gaffel vises ved friskt oppstart,
    # (b) «Jeg vet hva jeg vil ha» (entryPickManual) tar deg til steg 1, (c)
    # fanebytte-guarden hindrer fortsatt tilbakestilling, (d) et gjenopprettet
    # oppsett HOPPER OVER gaffelen (ikke avbryt påbegynt arbeid), (e) de gamle
    # sikringene: wiz-returning borte, ingen døde funksjoner, wizGoto kaster ikke.
    r21 = page.evaluate("""() => {
      // (a) friskt oppstart, ingen gjenopprettet oppsett → gaffel
      window._restoredSetup = false;
      window._wizEnteredOnce = false;
      mobShowTab('tips');
      mobShowTab('settings');
      const entryStep = window._wizStep;                       // 0 = gaffel
      const forkVisible = document.getElementById('wiz-entry').style.display !== 'none';
      // (a2) v6.21-feil: Dør A (Smart-plan) skjuler gaffelen og bytter fane —
      // retur til Planlegging skal vise gaffelen igjen, IKKE en blank skjerm.
      entryPickSmart();
      const forkHiddenAfterSmart = document.getElementById('wiz-entry').style.display === 'none';
      mobShowTab('tips');
      mobShowTab('settings');
      const forkBackNotBlank = document.getElementById('wiz-entry').style.display !== 'none' && window._wizStep === 0;
      // (a3) logoen tar deg tilbake til gaffelen fra en hvilken som helst fane
      mobShowTab('tips');
      goToEntryFork();
      const logoReturnsToFork = document.getElementById('mob-settings').classList.contains('active')
        && document.getElementById('wiz-entry').style.display !== 'none';
      // (b) Dør B → steg 1
      entryPickManual();
      const stepAfterManual = window._wizStep;                 // 1
      // (c) fanebytte-guarden holder
      wizGoto(2);
      mobShowTab('tips');
      mobShowTab('settings');
      const stepAfterTabSwitch = window._wizStep;              // 2
      // (d) gjenopprettet oppsett hopper over gaffelen
      window._restoredSetup = true;
      window._wizEnteredOnce = false;
      mobShowTab('tips');
      mobShowTab('settings');
      const restoredSkipsFork = window._wizStep === 1;
      let gotoThrew = false;
      try{ wizGoto(1); }catch(e){ gotoThrew = true; }
      return {
        entryStep, forkVisible, forkHiddenAfterSmart, forkBackNotBlank, logoReturnsToFork,
        stepAfterManual, stepAfterTabSwitch, restoredSkipsFork, gotoThrew,
        returningElementGone: !document.getElementById('wiz-returning'),
        noStaleFunctions: typeof window.wizDecideStart === 'undefined' && typeof window.wizUseLastConfig === 'undefined'
      };
    }""")
    ok21 = (
      r21['entryStep'] == 0 and r21['forkVisible'] and
      r21['forkHiddenAfterSmart'] and r21['forkBackNotBlank'] and r21['logoReturnsToFork'] and
      r21['stepAfterManual'] == 1 and r21['stepAfterTabSwitch'] == 2 and
      r21['restoredSkipsFork'] and not r21['gotoThrew'] and
      r21['returningElementGone'] and r21['noStaleFunctions']
    )
    results.append(('entry_fork_smart_return_not_blank_logo_returns_and_manual_to_step_1', ok21, r21))

    # v5.91: Rune sitt scenario — han vet han faktisk KAN ordne deigen kl.
    # 14:00 den dagen, men gidder ikke gå inn og redigere pizzatiden for én
    # enkelt dag. Ny "Dette er greit — fortsett likevel"-knapp på tidskonflikt-
    # varselet (kun busy/natt, ikke deigens fysiske begrensninger). Tester at
    # (1) knappen finnes for en pizzatid-konflikt, (2) et klikk bytter boksen
    # til en nøytral bekreftelse i stedet for å bare skjule den, (3) sjekken
    # sier "Planen holder — med ett godtatt forbehold" i stedet for å late som
    # ingenting skjedde ELLER late som noe fortsatt er uløst, og (4) "Angre"
    # tar deg tilbake til det ekte varselet.
    r22 = page.evaluate("""() => {
      const none = [['12:00','12:01'], null];
      window._pizzatidSchedule = {mon:none,tue:none,wed:none,thu:none,fri:none,sat:none,sun:none};
      _dismissedWarnings.clear(); _acceptedConflicts.clear();
      S.type='napoletana'; S.method='standard'; S.mode='end';
      S.mel=500; S.hydro=65; S.cold=48; S.temp=22; S.meltype='couco';
      const far = new Date(Date.now() + 10*24*3600000);
      const p2 = n => String(n).padStart(2,'0');
      document.getElementById('mob-ed').value = far.getFullYear()+'-'+p2(far.getMonth()+1)+'-'+p2(far.getDate());
      document.getElementById('mob-et').value = '18:00';
      mobShowTab('settings'); wizGoto(3);

      const check = () => document.getElementById('wiz-check');
      const before = check().innerHTML;
      const acceptBtn = Array.from(check().querySelectorAll('button'))
        .find(b => b.textContent.includes('fortsett likevel'));
      const hadAcceptBtn = !!acceptBtn;

      if (acceptBtn) acceptBtn.click();
      const afterAccept = check().innerHTML;

      const undoLink = Array.from(check().querySelectorAll('span'))
        .find(el => el.textContent.trim() === 'Angre');
      const hadUndo = !!undoLink;
      if (undoLink) undoLink.click();
      const afterUndo = check().innerHTML;

      _acceptedConflicts.clear(); _dismissedWarnings.clear();
      return {
        beforeHadWarning: before.includes('Et steg havner'),
        hadAcceptBtn,
        afterAcceptIsGreenWithCaveat: afterAccept.includes('med ett godtatt forbehold'),
        afterAcceptHasNeutralBox: afterAccept.includes('data-accepted') && afterAccept.includes('Du har godtatt'),
        afterAcceptNoLongerAmberWarning: !afterAccept.includes('Et steg havner'),
        hadUndo,
        afterUndoShowsRealWarningAgain: afterUndo.includes('Et steg havner') && !afterUndo.includes('Planen holder')
      };
    }""")
    ok22 = (
      r22['beforeHadWarning'] and r22['hadAcceptBtn'] and
      r22['afterAcceptIsGreenWithCaveat'] and r22['afterAcceptHasNeutralBox'] and
      r22['afterAcceptNoLongerAmberWarning'] and r22['hadUndo'] and
      r22['afterUndoShowsRealWarningAgain']
    )
    results.append(('accept_time_conflict_anyway_without_lying_about_it', ok22, r22))

    # (v5.92-testen pc_guide_modal_button_has_readable_contrast er fjernet i v6.36
    # sammen med selve «Kom i gang»-modalen — se changelog.)

    # v5.94: REELL BUG (Runes skjermbilde) -- currentUserName() ble kalt fra 4
    # steder (lagre bakst, legge til notat) men var aldri definert. Kastet
    # ReferenceError synkront inni JSON.stringify(), FOR fetch() i det hele
    # tatt startet -- "Kunne ikke lagre... (currentUserName is not defined)".
    # Tester at funksjonen finnes, ikke kaster med eller uten innlogget
    # bruker, og returnerer riktig navn naar en bruker er satt.
    r24 = page.evaluate("""() => {
      const saved = localStorage.getItem('pizzaUser');
      let withUserThrew = false, withoutUserThrew = false, name = null;
      localStorage.setItem('pizzaUser', JSON.stringify({id:'t1', name:'Rune'}));
      try { name = currentUserName(); } catch(e) { withUserThrew = true; }
      localStorage.removeItem('pizzaUser');
      let emptyResult = null;
      try { emptyResult = currentUserName(); } catch(e) { withoutUserThrew = true; }
      if (saved) localStorage.setItem('pizzaUser', saved); else localStorage.removeItem('pizzaUser');
      return {
        exists: typeof currentUserName === 'function',
        withUserThrew, withoutUserThrew, name, emptyResult
      };
    }""")
    ok24 = (
      r24['exists'] and not r24['withUserThrew'] and not r24['withoutUserThrew'] and
      r24['name'] == 'Rune' and r24['emptyResult'] == ''
    )
    results.append(('current_user_name_defined_and_never_throws', ok24, r24))

    # v5.95: ny "trenger du"-chiprad over stegbeskrivelsen -- viser mengdene
    # som chips i tillegg til (ikke i stedet for) prosaen, slik at man kan se
    # hva man trenger uten a lese hele teksten. Tester at chipsene finnes og
    # stemmer med de samme tallene som star i selve teksten (samme kilde-
    # variabler, kan ikke drifte fra hverandre), for bade Kveldsdeig (steget
    # fra Runes skjermbilde) og Standard, og at PC- og mobilrendring viser
    # identiske chips siden renderSteps() er delt.
    # v0.690 (skisse B): ingrediens-chips vises nå PÅ FORESPØRSEL (bak «🧾 N
    # ingredienser»). Åpne dem per steg (_openIng) og sjekk at tallene stemmer, og
    # at PC- og mobilrendring viser identiske chips siden renderSteps() er delt.
    r25 = page.evaluate("""() => {
      resetTestState();
      window._openIng=new Set([0]); window._openSub=new Set(); window._openTip=new Set();
      S.type='napoletana'; S.method='kveld'; S.kveldH=15; S.mel=500; S.hydro=65;
      S.mode='end'; S.temp=22; S.gjaer='torr';
      mobShowTab('plan'); mobGen();
      const mobStep = document.querySelector('#mob-plan-content .mob-step');
      const mobChips = mobStep ? Array.from(mobStep.querySelectorAll('.mob-needchip')).map(c=>c.textContent) : [];

      document.body.classList.remove('mob-mode'); document.body.classList.add('pc-mode');
      gen();
      const pcStep = document.querySelector('#p-plan .step');
      const pcChips = pcStep ? Array.from(pcStep.querySelectorAll('.needchip')).map(c=>c.textContent) : [];
      document.body.classList.remove('pc-mode'); document.body.classList.add('mob-mode');

      S.method='standard'; S.cold=48; window._openIng=new Set([0]);
      mobGen();
      const stdStep = document.querySelector('#mob-plan-content .mob-step');
      const stdChips = stdStep ? Array.from(stdStep.querySelectorAll('.mob-needchip')).map(c=>c.textContent) : [];
      window._openIng=new Set();
      return { mobChips, pcChips, stdChips };
    }""")
    ok25 = (
      r25['mobChips'] == ['🫙 1.01g tørrgjær', '💧 20g lunkent vann', '🍯 1 ts honning'] and # v0.824: kickstarten foerst
      r25['pcChips'] == r25['mobChips'] and
      len(r25['stdChips']) > 0
    )
    results.append(('step_needs_chips_correct_and_pc_mobile_parity', ok25, r25))

    # v0.688 (skisse B): Understeg og Tips vises PER STEG med små ikoner — kun på
    # steg som faktisk har innhold. Ingen global bryter lenger. Klikk et stegs
    # 📋-ikon utvider nettopp det stegets understeg (avhakbare i aktive steg), og
    # avsnittsteksten er fortsatt der som fallback når det er sammenslått.
    r26 = page.evaluate("""() => {
      resetTestState();
      window._openSub=new Set(); window._openTip=new Set(); window._checkedSubsteps.clear();
      S.type='napoletana'; S.method='standard'; S.mel=500; S.hydro=65; S.cold=24;
      S.mode='end'; S.temp=22; S.gjaer='torr';
      mobShowTab('plan'); mobGen();
      const plan=()=>document.getElementById('mob-plan-content');
      const noGlobal = !plan().innerHTML.includes('Vis understeg') && !plan().innerHTML.includes('Understeg PÅ') && !plan().innerHTML.includes('Vis forklaringer');
      const icons=[...plan().querySelectorAll('.step-detail-btn')];
      const hasIcons=icons.length>0;
      const subBtn=icons.find(b=>b.textContent.trim()==='📋');
      const listsBefore=plan().querySelectorAll('.substep-list').length;
      // v0.693: understeg ERSTATTER desc — åpner du ett stegs 📋 forsvinner nettopp
      // det stegets avsnittstekst (mob-sdesc), og sjekklista tar plassen.
      const descsBefore=plan().querySelectorAll('.mob-sdesc').length;
      if(subBtn) subBtn.click();
      const listsAfter=plan().querySelectorAll('.substep-list').length;
      const descsAfter=plan().querySelectorAll('.mob-sdesc').length;
      const expandsOne = listsAfter===listsBefore+1;
      const descReplaced = descsAfter === descsBefore - 1;
      const item=plan().querySelector('.substep-item[onclick]');
      let checkedWorks=null;
      if(item){ item.click(); checkedWorks=!!plan().querySelector('.substep-item.substep-done'); }
      window._openSub=new Set(); window._openTip=new Set(); window._checkedSubsteps.clear();
      return { noGlobal, hasIcons, expandsOne, descReplaced, checkedWorks };
    }""")
    ok26 = (r26['noGlobal'] and r26['hasIcons'] and r26['expandsOne'] and r26['descReplaced'] and r26['checkedWorks'])
    results.append(('substep_and_tips_shown_per_step_via_icons', ok26, r26))


def _atferd_2(page, results):

    # v6.13 (BACKLOG F1): understeg-avhaking huskes — lastes med lagret deig
    # (openBake). (F2 «husk visning globalt» utgikk i v0.688 (skisse B): understeg
    # vises nå per steg, transient — ikke en global husket modus.)
    r26b = page.evaluate("""() => {
      resetTestState();
      window._bakesCache = [{ id:'bake_test_ff', name:'Test', status:'active',
        config:{...S}, anchorMode:'start', anchorISO:new Date().toISOString(),
        checkedSteps:[0,1], checkedIngredients:['Mel'], checkedSubsteps:['0-0','2-1'] }];
      try{ openBake('bake_test_ff'); }catch(e){}
      const loadedSubsteps = [...window._checkedSubsteps].sort();
      window._activeDeigId=null; window._checkedSubsteps=new Set();
      return { loadedSubsteps };
    }""")
    ok26b = (r26b['loadedSubsteps'] == ['0-0','2-1'])
    results.append(('substep_checkoffs_load_from_saved_dough', ok26b, r26b))

    # v6.13 (BACKLOG F3): paabegynt oppsett persisteres til localStorage og
    # rehydreres. Kun for USAGDE oppsett (no-op naar _activeDeigId er satt);
    # rene visningspreferanser holdes utenfor; "Start ny deig" + standard rydder.
    r26c = page.evaluate("""() => {
      resetTestState();
      window._activeDeigId = null;
      // ikke-standard oppsett -> persistSetup lagrer det (uten view-prefs).
      S.type='chicago'; S.method='kveld'; S.mel=750; S.hydro=60; S.mode='end';
      try{ localStorage.removeItem('pizzaSetup'); }catch(e){}
      persistSetup();
      let stored=null; try{ stored = JSON.parse(localStorage.getItem('pizzaSetup')); }catch(e){}
      const hasViewPrefs = !!stored && ('showHelp' in stored || 'showSubsteps' in stored);

      // rehydrer fra localStorage etter aa ha nullstilt S i minnet.
      Object.assign(S, DEF);
      const restored = restoreSetup();
      const after = { type:S.type, method:S.method, mel:S.mel, hydro:S.hydro, mode:S.mode };

      // lagret deig eier egen tilstand -> persistSetup skal no-oppe.
      try{ localStorage.removeItem('pizzaSetup'); }catch(e){}
      window._activeDeigId='bake_x'; S.type='langpanne'; persistSetup();
      let storedWhenActive=null; try{ storedWhenActive = localStorage.getItem('pizzaSetup'); }catch(e){}
      window._activeDeigId=null;

      // standard-oppsett -> ingenting aa gjenopprette, noekkel fjernes.
      try{ localStorage.setItem('pizzaSetup','{\\"type\\":\\"chicago\\"}'); }catch(e){}
      Object.assign(S, DEF); S.mode=DEF.mode; persistSetup();
      let afterDefault=null; try{ afterDefault = localStorage.getItem('pizzaSetup'); }catch(e){}

      try{ localStorage.removeItem('pizzaSetup'); }catch(e){}
      return { stored, hasViewPrefs, restored, after, storedWhenActive, afterDefault };
    }""")
    ok26c = (
      r26c['stored'] and r26c['stored']['type']=='chicago' and r26c['stored']['method']=='kveld' and
      r26c['stored']['mel']==750 and r26c['stored']['mode']=='end' and
      r26c['hasViewPrefs'] is False and
      r26c['restored'] and r26c['after'] == {'type':'chicago','method':'kveld','mel':750,'hydro':60,'mode':'end'} and
      r26c['storedWhenActive'] is None and r26c['afterDefault'] is None
    )
    results.append(('setup_persists_and_restores_across_reload', ok26c, r26c))

    # v0.686: F5-«nå/neste»-stripa er FJERNET (duplikerte lista + konkurrerte med
    # nå-uthevingen/Fokus). Vokt at den ikke sniker seg tilbake: funksjonene/CSS-en
    # skal være borte, og planen skal ikke inneholde en next-strip.
    r26d = page.evaluate("""() => {
      window._planChosen=true; setLayout('mob'); mobShowTab('plan'); try{mobGen();}catch(e){}
      const planHtml=(document.getElementById('mob-plan-content')||{}).innerHTML||'';
      return {
        stripeFnGone: typeof nextStepStripeHTML==='undefined',
        tickerFnGone: typeof startNextStepTicker==='undefined',
        countdownFnGone: typeof f5CountdownFromMs==='undefined',
        noStripInPlan: !planHtml.includes('next-strip'),
        scrollStillExists: typeof scrollToNextStep==='function'
      };
    }""")
    ok26d = all(r26d.get(k) for k in ['stripeFnGone','tickerFnGone','countdownFnGone','noStripInPlan','scrollStillExists'])
    results.append(('f5_next_step_stripe_removed', ok26d, r26d))

    # v5.98: REELL BUG (Rune) -- "jeg ser knappen, men ingenting skjer naar
    # jeg trykker". Ikke en klikk-feil: bryteren virket helt fint (label
    # byttet til PAA, S.showSubsteps flippet), men Kveldsdeig -- metoden Rune
    # faktisk har testet med hele denne oekten -- hadde INGEN substeps
    # skrevet ennaa. Bare Standard hadde faatt dem i v5.96/97, saa alt falt
    # tilbake til gammel tekst, og ingenting SYNLIG endret seg. Lagt til
    # substeps paa alle 4 av Kveldsdeigs egne steg (mix, form, kjoleskap,
    # temperer) -- bake-steget mangler fortsatt, samme kjente grense som
    # Standard. Tester at PAA faktisk viser understeg-lister for Kveldsdeig
    # spesifikt, ikke bare at knappen reagerer.
    r27 = page.evaluate("""() => {
      resetTestState();
      window._openSub=new Set(); window._openTip=new Set();
      S.type='napoletana'; S.method='kveld'; S.kveldH=15; S.mel=500; S.hydro=65;
      S.mode='end'; S.temp=22; S.gjaer='torr';
      mobShowTab('plan'); mobGen();
      const n = document.querySelectorAll('#mob-plan-content .mob-step').length;
      // v0.691: selve stegteksten (desc) vises som standard. v0.693: når understeg
      // åpnes ERSTATTER de desc — så etter at alle er åpnet er det ingen desc igjen.
      const descsBefore = document.querySelectorAll('#mob-plan-content .mob-sdesc').length;
      window._openSub=new Set([...Array(n).keys()]); mobGen(); // åpne alle steg per-steg
      const result = {
        descsBefore, n,
        substepLists: document.querySelectorAll('#mob-plan-content .substep-list').length,
        descsAfter: document.querySelectorAll('#mob-plan-content .mob-sdesc').length,
        firstItems: document.querySelector('#mob-plan-content .mob-step').querySelectorAll('.substep-item').length
      };
      window._openSub=new Set(); mobGen();
      return result;
    }""")
    # v0.739: testen krevde tidligere nøyaktig 5 steg. Det gjorde den til en
    # skjult stegteller — den røk da Kveldsdeig med rette fikk forvarmingssteget
    # sitt. Poenget er DEKNINGEN: hvert steg, uansett hvor mange de er, har
    # understeg, og når de åpnes erstatter de stegteksten. Antallet er frosset i
    # `kveld`-baselinen, som er stedet det hører hjemme.
    ok27 = (
      r27['n'] >= 5 and r27['descsBefore'] == r27['n'] and r27['substepLists'] == r27['n'] and
      r27['descsAfter'] == 0 and r27['firstItems'] == 3 # v0.824: foerste steg er kickstarten (3 understeg)
    )
    results.append(('substep_coverage_extended_to_kveldsdeig', ok27, r27))

    # v5.99: "alle oppskrifter maa faa understeg" -- fullfoert hele sveipet.
    # Tester at HVER metode (Standard/Poolish/Biga/Hurtigdeig/Kveldsdeig/
    # Mania-poolish/Ingen elting) har substeps paa ABSOLUTT alle sine steg naar
    # bryteren er PAA -- null gjenvaerende avsnittstekst noe sted, inkludert
    # det delte bakestegetet (bakeSubsteps()) som var det siste gjentatte hullet
    # gjennom v5.96-98.
    r28 = page.evaluate("""() => {
      resetTestState();
      const scenarios = [
        ['standard', {cold:24}], ['poolish', {poolishH:14, cold:24}],
        ['biga', {bigaH:18, cold:24}], ['hurtig', {hurtigH:5}],
        ['kveld', {kveldH:10}], ['mania', {}]
      ];
      const out = {};
      // Åpne ALLE steg per-steg (skisse B) i stedet for en global bryter.
      const openAll=()=>{ const n=document.querySelectorAll('#mob-plan-content .mob-step').length; window._openSub=new Set([...Array(n).keys()]); mobGen(); return n; };
      scenarios.forEach(([method, extra]) => {
        window._openSub=new Set();
        S.type='napoletana'; S.method=method; S.mel=500; S.hydro=65;
        S.mode='end'; S.temp=22; S.gjaer='torr';
        Object.keys(extra).forEach(k => S[k]=extra[k]);
        mobShowTab('plan'); mobGen();
        const total = openAll();
        out[method] = {
          total,
          lists: document.querySelectorAll('#mob-plan-content .substep-list').length,
          descsLeft: document.querySelectorAll('#mob-plan-content .mob-sdesc').length
        };
      });
      window._openSub=new Set();
      S.type='ingenelting'; S.mel=500; S.hydro=75; S.mode='end'; S.temp=22; S.gjaer='torr';
      mobShowTab('plan'); mobGen();
      const total2 = openAll();
      out['ingenelting'] = {
        total: total2,
        lists: document.querySelectorAll('#mob-plan-content .substep-list').length,
        descsLeft: document.querySelectorAll('#mob-plan-content .mob-sdesc').length
      };
      window._openSub=new Set(); S.type='napoletana'; mobGen();
      return out;
    }""")
    # v0.693: understeg erstatter desc når de åpnes — så med alle understeg åpne er
    # det ingen gjenværende avsnittstekst, og hvert steg har en understeg-liste.
    ok28 = all(r28[m]['lists'] == r28[m]['total'] and r28[m]['descsLeft'] == 0 for m in r28)
    results.append(('every_method_has_full_substep_coverage', ok28, r28))

    # v0.688 (skisse B): Understeg/Tips flyttet fra globale verktøyrad-knapper til
    # PER-STEG-ikoner. Verktøyraden i Tidsplan har nå KUN Juster; ingen global
    # understeg/tips-bryter. Tips vises per steg: klikk et stegs 💡-ikon viser
    # nettopp det stegets tips-boks. Wizardens kompakte statuslinjer beholder
    # Juster inline, uten understeg/tips-rot.
    r29 = page.evaluate("""() => {
      resetTestState();
      window._openSub=new Set(); window._openTip=new Set();
      S.type='napoletana'; S.method='kveld'; S.kveldH=15; S.mel=500; S.hydro=65;
      S.mode='end'; S.temp=22; S.gjaer='torr';
      mobShowTab('plan'); mobGen();
      const plan=()=>document.getElementById('mob-plan-content');
      const juster = !!plan().querySelector('button[onclick="wizOpenFinjusterFromPlan()"]');
      const noGlobalToggles = !plan().querySelector('button[onclick="toggleSubsteps()"]') && !plan().querySelector('button[onclick="toggleHelpFromPlan()"]');
      // Tips per steg: finn et stegs Tips-ikon, klikk, verifiser tips-boks kom
      const tipsBoxesBefore = plan().querySelectorAll('.mob-stip').length;
      const tipBtn=[...plan().querySelectorAll('.step-detail-btn')].find(b=>b.textContent.trim()==='💡');
      if(tipBtn) tipBtn.click();
      const tipsBoxesAfter = plan().querySelectorAll('.mob-stip').length;

      mobShowTab('settings'); wizGoto(2);
      const wizHasJuster = !!document.querySelector('#wiz-status-step2 button[onclick="wizOpenFinjusterFromPlan()"]');
      const wizHasToggles = !!document.querySelector('#wiz-status-step2 button[onclick="toggleSubsteps()"]') || !!document.querySelector('#wiz-status-step2 button[onclick="toggleHelpFromPlan()"]');
      window._openTip=new Set();
      return { juster, noGlobalToggles, tipsBoxesBefore, tipsBoxesAfter, hadTipBtn:!!tipBtn, wizHasJuster, wizHasToggles };
    }""")
    ok29 = (
      r29['juster'] and r29['noGlobalToggles'] and r29['hadTipBtn'] and
      r29['tipsBoxesBefore'] == 0 and r29['tipsBoxesAfter'] > 0 and
      r29['wizHasJuster'] and not r29['wizHasToggles']
    )
    results.append(('plan_toolbar_juster_only_details_moved_per_step', ok29, r29))

    # v6.01: "Start ny deig"-knapp. doReset() var alltid i koden men koblet
    # til INGEN knapp -- testet direkte for bygging (26.07) og fant to reelle
    # bugs i selve funksjonen: (1) window._checkedSubsteps ble aldri tomt, (2)
    # den nullstilte kaldtid til en gammel hardkodet 1 i stedet for DEF.cold
    # (24), rett etter at Object.assign(S,DEF) allerede hadde satt den riktig
    # -- saa "nullstillingen" saa ut til aa virke men S.cold endte feil hver
    # gang. Begge fikset ved kilden. Tester hele kjeden: banner skjult paa
    # standard, vises med riktig tekst naar man er borte fra standard, og et
    # ekte knappeklikk fjerner banner + nullstiller alt + sender til steg 1.
    r30 = page.evaluate("""() => {
      resetTestState();
      mobShowTab('settings'); wizGoto(1);
      const bannerAtDefault = document.getElementById('wiz-fresh-banner').style.display;

      S.type='chicago'; S.method='kveld'; S.kveldH=15; S.mel=750; S.hydro=60;
      S.mode='end'; S.temp=24; S.gjaer='fersk';
      window._checked = new Set([0,1]);
      window._checkedSubsteps = new Set(['0-0','1-2']);
      wizGoto(2); wizGoto(1);
      const bannerAfterChange = document.getElementById('wiz-fresh-banner').style.display;
      const bannerText = document.getElementById('wiz-fresh-banner-txt').textContent;

      const btn = document.querySelector('#wiz-fresh-banner button[onclick="doReset()"]');
      const hadBtn = !!btn;
      btn.click();

      return {
        bannerAtDefault, bannerAfterChange, bannerText, hadBtn,
        // v0.833: fasit for navnedelen leses fra registeret (mN), saa et
        // navnebytte ikke feller en test om nullstillingsknappen.
        bannerFasit: 'Fortsetter: Chicago · '+mN('kveld'),
        wizStepAfterReset: window._wizStep,
        typeAfterReset: S.type, coldAfterReset: S.cold,
        checkedAfterReset: [...window._checked],
        checkedSubstepsAfterReset: [...window._checkedSubsteps],
        bannerAfterReset: document.getElementById('wiz-fresh-banner').style.display
      };
    }""")
    ok30 = (
      r30['bannerAtDefault'] == 'none' and r30['bannerAfterChange'] == 'flex' and
      r30['bannerText'] == r30['bannerFasit'] and r30['hadBtn'] and
      r30['wizStepAfterReset'] == 1 and r30['typeAfterReset'] == 'napoletana' and
      r30['coldAfterReset'] == 24 and r30['checkedAfterReset'] == [] and
      r30['checkedSubstepsAfterReset'] == [] and r30['bannerAfterReset'] == 'none'
    )
    results.append(('start_ny_deig_button_resets_everything_and_returns_to_step_1', ok30, r30))

    # v6.01: REELL BUG (Rune, bekreftet direkte) -- avkrysningsstatus var
    # indeksbasert, ikke innholdsbasert. Bytter pizzatype/metode midt i okten
    # lot gamle avkrysninger henge igjen paa feil steg. Tester at et klikk paa
    # den ALLEREDE valgte verdien IKKE tommer noe (ingen falsk nullstilling),
    # mens et faktisk bytte av type ELLER metode tommer alle tre tilstander,
    # bade pa mobil og PC.
    # v6.12 (BACKLOG #5): utvidet -- oven og gjaer skriver ogsaa om steg-INNHOLD
    # (steketemp/-tid, gjaertype/-mengde), saa endring av dem nullstiller na ogsaa
    # avhaking. kjokkenmaskin er BEVISST utelatt (samme logiske eltesteg, kun
    # teknikk-ordlyd) og skal fortsatt IKKE nullstille.
    r31 = page.evaluate("""() => {
      resetTestState();
      mobShowTab('settings'); wizGoto(1);
      window._checked = new Set([0,1]);
      window._checkedIngredients = new Set(['a','b']);
      window._checkedSubsteps = new Set(['0-0']);

      const currentTypePill = document.querySelector('#mob-gtype .pill.on');
      currentTypePill.click();
      const afterSameClick = { c: [...window._checked], i: [...window._checkedIngredients], s: [...window._checkedSubsteps] };

      const otherTypePill = Array.from(document.querySelectorAll('#mob-gtype .pill')).find(p => !p.classList.contains('on'));
      otherTypePill.click();
      const afterTypeChange = { c: [...window._checked], i: [...window._checkedIngredients], s: [...window._checkedSubsteps] };

      window._checked = new Set([0]);
      window._checkedSubsteps = new Set(['1-1']);
      wizGoto(2);
      // v0.833: kortet finnes paa data-noekkelen, ikke paa navnet i teksten.
      const kveldCard = Array.from(document.querySelectorAll('#mob-gmet > div')).find(c => c.dataset.v === 'kveld');
      kveldCard.click();
      const afterMethodChange = { c: [...window._checked], s: [...window._checkedSubsteps], method: S.method };

      // oven: bytte av ovntype nullstiller (steketemp/-tid endres i steketrinnet).
      wizGoto(1);
      window._checked = new Set([0,1]); window._checkedSubsteps = new Set(['2-0']);
      const otherOven = Array.from(document.querySelectorAll('#mob-govn .pill')).find(p => !p.classList.contains('on'));
      otherOven.click();
      const afterOvenChange = { c: [...window._checked], s: [...window._checkedSubsteps] };

      // oven: klikk paa allerede valgt ovntype nullstiller IKKE.
      window._checked = new Set([3]);
      document.querySelector('#mob-govn .pill.on').click();
      const afterSameOven = { c: [...window._checked] };

      // gjaer: bytte av gjaertype nullstiller (grammengde/type endres i gjaer-stegene).
      window._checked = new Set([0]); window._checkedIngredients = new Set(['x']);
      const otherGjaer = Array.from(document.querySelectorAll('#mob-ggj .pill')).find(p => !p.classList.contains('on'));
      otherGjaer.click();
      const afterGjaerChange = { c: [...window._checked], i: [...window._checkedIngredients] };

      // kjokkenmaskin: BEVISST utelatt -- endring skal IKKE nullstille.
      window._checked = new Set([4,5]);
      const otherKm = Array.from(document.querySelectorAll('#mob-gkm .pill')).find(p => !p.classList.contains('on'));
      otherKm.click();
      const afterKmChange = { c: [...window._checked] };

      return { afterSameClick, afterTypeChange, afterMethodChange, afterOvenChange, afterSameOven, afterGjaerChange, afterKmChange };
    }""")
    ok31 = (
      r31['afterSameClick']['c'] == [0,1] and r31['afterSameClick']['i'] == ['a','b'] and r31['afterSameClick']['s'] == ['0-0'] and
      r31['afterTypeChange']['c'] == [] and r31['afterTypeChange']['i'] == [] and r31['afterTypeChange']['s'] == [] and
      r31['afterMethodChange']['c'] == [] and r31['afterMethodChange']['s'] == [] and r31['afterMethodChange']['method'] == 'kveld' and
      r31['afterOvenChange']['c'] == [] and r31['afterOvenChange']['s'] == [] and
      r31['afterSameOven']['c'] == [3] and
      r31['afterGjaerChange']['c'] == [] and r31['afterGjaerChange']['i'] == [] and
      r31['afterKmChange']['c'] == [4,5]
    )
    results.append(('checkbox_progress_clears_on_content_changing_fields_only', ok31, r31))

    # v6.12 (BACKLOG #6): Hurtigdeig -- begge gjaeringsfasene (bulk ba,
    # etterheving afm) skal temp-skaleres med tf(). Foer var kun ba skalert;
    # afm sto fast, saa samme deigs to faser reagerte ulikt paa temperatur.
    # Ved 22C (tf=1) skal tallene vaere uendret (baseline urort); ved 28C
    # (tf=0.5) skal BEGGE krympe med samme faktor.
    r31b = page.evaluate("""() => {
      resetTestState();
      S.method='hurtig'; S.hurtigH=5; S.gjaer='torr';
      const anchor = new Date(2026,0,1,12,0);
      S.temp=22; const a22 = hurtigSteps(anchor);
      S.temp=28; const a28 = hurtigSteps(anchor);
      return { ba22:a22.ba, afm22:a22.afm, ba28:a28.ba, afm28:a28.afm };
    }""")
    # 22C: uendret fra formelen (ba=5*0.6*60=180, afm=(5-3-0.25)*60=105).
    baseline22 = r31b['ba22'] == 180 and r31b['afm22'] == 105
    # 28C: begge krympet (afm var lik afm22 foer fiksen -> naa mindre).
    both_shrink = r31b['ba28'] < r31b['ba22'] and r31b['afm28'] < r31b['afm22']
    # Samme skaleringsfaktor paa begge faser (innenfor avrunding).
    consistent = abs(r31b['ba28']/r31b['ba22'] - r31b['afm28']/r31b['afm22']) < 0.03
    ok31b = baseline22 and both_shrink and consistent
    results.append(('hurtig_both_ferment_phases_scale_with_temperature', ok31b, r31b))

    # BACKLOG #5 (full fiks): avhaking er na INNHOLDSBASERT. Aa dra en glidebryter
    # (mel/hydro/temp/kjol) skal fjerne haken paa steg hvis INNHOLD endret seg
    # (grammengder/temp/minutter), men beholde haken paa steg som IKKE endret seg.
    # Tester ogsaa bakoverkompatibilitet: en gammel indeks-basert hake (lagret for
    # denne endringen) lyser fortsatt, og migreres til signatur naar den toggles.
    r31c = page.evaluate("""() => {
      resetTestState();
      setLayout('mob');
      S.type='napoletana'; S.method='standard'; S.mel=500; S.hydro=65; S.cold=48; S.temp=22; S.mode='start'; S.gjaer='torr';
      mobShowTab('plan'); mobGen();
      const s500 = (window._steps||[]).slice();
      S.mel=600; mobGen();
      const s600 = (window._steps||[]).slice();
      S.mel=500; mobGen();
      // finn ett mel-avhengig steg (signatur endres) og ett mel-uavhengig steg
      let depIdx=-1, indepIdx=-1;
      for(let i=0;i<Math.min(s500.length,s600.length);i++){
        if(stepSig(s500[i])!==stepSig(s600[i])){ if(depIdx<0) depIdx=i; }
        else if(indepIdx<0) indepIdx=i;
      }
      // hak av begge (innholdsbasert) ved mel=500
      window._checked=new Set();
      toggleStepDone(depIdx); toggleStepDone(indepIdx);
      const before={dep:stepChecked(window._steps[depIdx],depIdx), indep:stepChecked(window._steps[indepIdx],indepIdx)};
      // dra mel til 600 -> dep-stegets innhold endres, indep-steget ikke
      S.mel=600; mobGen();
      const st=window._steps||[];
      const after={dep:stepChecked(st[depIdx],depIdx), indep:stepChecked(st[indepIdx],indepIdx)};
      // legacy: en gammel indeks-hake skal fortsatt vises som avhaket
      S.mel=500; mobGen();
      window._checked=new Set([indepIdx]);
      const legacyShown = stepChecked(window._steps[indepIdx], indepIdx);
      // og toggling av den fjerner den (migrerer bort fra indeks)
      toggleStepDone(indepIdx);
      const legacyClearedOff = !stepChecked(window._steps[indepIdx], indepIdx) && window._checked.size===0;
      return { depIdx, indepIdx, before, after, legacyShown, legacyClearedOff };
    }""")
    ok31c = (
      r31c['depIdx'] >= 0 and r31c['indepIdx'] >= 0 and
      r31c['before']['dep'] is True and r31c['before']['indep'] is True and
      r31c['after']['dep'] is False and r31c['after']['indep'] is True and
      r31c['legacyShown'] is True and r31c['legacyClearedOff'] is True
    )
    results.append(('checkbox_content_keyed_drops_stale_slider_changes_keeps_unaffected', ok31c, r31c))

    # v6.01: Hurtigdeig fikk et nytt forste steg (gjaer-kickstart: lunkent
    # vann + honning, ~5 min for melet tilsettes) og en semulegryn-tips paa
    # stekesteget. Tester at kjeden fortsatt henger sammen uten hull/overlapp
    # etter at et steg ble satt inn forst, og at begge nye elementene faktisk
    # finnes.
    # v0.810: «Etterheving + forvarme» ble splittet — ovnssteget (dur:0,
    # dispLoc:'ovn') ligger nå MED VILJE inne i etterhevingen, som i alle andre
    # metoder. Kjedesjekken hopper derfor over det, og splitten fryses:
    # eget ovnssteg preheatMin() foer steking, Hurtigdeigens maaltemperatur
    # navngitt i det (samme tall som stekesteget), og et rent etterhevingssteg
    # som ikke lenger ber deg fyre ovnen.
    r32 = page.evaluate("""() => {
      resetTestState();
      S.type='napoletana'; S.method='hurtig'; S.hurtigH=4; S.mel=500; S.hydro=65;
      S.mode='end'; S.temp=22; S.gjaer='torr';
      mobShowTab('plan'); mobGen();
      const steps = window._steps || [];
      const kjede = steps.filter(s => s.dispLoc !== 'ovn');
      let chainOk = true;
      for (let i = 0; i < kjede.length - 1; i++) {
        const end = new Date(kjede[i].at).getTime() + (kjede[i].dur||0)*60000;
        const nextStart = new Date(kjede[i+1].at).getTime();
        if (Math.abs(end - nextStart) > 60000) chainOk = false;
      }
      const ovn = steps.find(s => s.dispLoc === 'ovn');
      const etterhev = steps.find(s => String(s.title).startsWith('Etterheving'));
      const bake = steps[steps.length-1];
      const tmpTxt = String(bake.desc).split(' — ')[0];
      return {
        firstTitle: steps[0].title,
        chainOk,
        kickstartHasNeeds: !!(steps[0].needs && steps[0].needs.length),
        kickstartHasSubsteps: !!(steps[0].substeps && steps[0].substeps.length === 3),
        bakeTip: bake.tip,
        ovnTitle: ovn ? ovn.title : null,
        // ovnen skal paa preheatMin() minutter foer steking, dur 0
        ovnLeadMin: ovn ? Math.round((new Date(bake.at) - new Date(ovn.at))/60000) : null,
        preheatMin: preheatMin(),
        ovnDur: ovn ? (ovn.dur||0) : null,
        // Hurtigdeigens egen maaltemperatur staar i ovnssteget — samme tall
        // som stekesteget bruker (to dommere-vakt: ett tall, to visninger)
        ovnNavngirTemp: ovn ? String(ovn.desc).includes('Varm til') && String(ovn.desc).includes(tmpTxt) : false,
        etterhevTitle: etterhev ? etterhev.title : null,
        etterhevPassiv: etterhev ? etterhev.passive === true : false,
        // splitten: hevesteget skal ikke lenger nevne ovnen
        etterhevUtenOvn: etterhev ? !/ovn/i.test(String(etterhev.desc)) : false
      };
    }""")
    ok32 = (
      r32['firstTitle'] == 'Vekk gjæren (kickstart)' and r32['chainOk'] and
      r32['kickstartHasNeeds'] and r32['kickstartHasSubsteps'] and
      'semulegryn' in r32['bakeTip'].lower() and
      r32['ovnTitle'] == 'Sett på ovnen 🔥' and
      r32['ovnLeadMin'] == r32['preheatMin'] and r32['ovnDur'] == 0 and
      r32['ovnNavngirTemp'] and
      # F38 (v0.845): 81 - 18 skyv (3 emner, pizzaovn: vindu 36 min, sikter midten)
      r32['etterhevTitle'] == 'Etterheving (63 min)' and
      r32['etterhevPassiv'] and r32['etterhevUtenOvn']
    )
    results.append(('hurtig_yeast_kickstart_and_semolina_tip', ok32, r32))

    # Poolish kjøleskapspause (v6.09): et valgfritt kaldt hold av den modne poolishen
    # skal (1) sette inn et eget pause-steg, (2) holde steketiden FAST i end-modus, og
    # (3) flytte poolish-starten tilsvarende tidligere. Auto-valget skal aldri gi flere
    # vinduskonflikter enn uten pause.
    r33 = page.evaluate("""() => {
      const anchor=new Date('2026-08-01T18:00:00');
      S.type='napoletana'; S.method='poolish'; S.poolishCold=false; S.poolishH=14;
      S.cold=48; S.mel=500; S.hydro=65; S.temp=22; S.mode='end';
      const iso=d=>new Date(d).toISOString();
      S.poolishPauseH=0; const a=stepsForAnchor(anchor);
      S.poolishPauseH=12; const c=stepsForAnchor(anchor);
      const pauseStep=c.find(s=>String(s.title).includes('Kjøleskapspause'));
      // v0.785: pausen setter poolishen kaldt, og da må den tempereres før
      // blanding — ellers går to tredeler av deigmassen 3-gradig i maskinen.
      // Tempereringen tas AV pausen, ikke i tillegg: kald tid + temperering
      // skal fortsatt være de 12 timene brukeren valgte.
      const tempStep=c.find(s=>/ta poolish ut/i.test(String(s.title)));
      const mixStep=c.find(s=>/bland ferdig deig|elt ferdig deig/i.test(String(s.title)));
      const temperMin=(tempStep&&mixStep)?Math.round((new Date(mixStep.at)-new Date(tempStep.at))/60000):null;
      const firstDeltaMin=Math.round((new Date(a[0].at)-new Date(c[0].at))/60000);
      // auto-pause skal aldri være verre enn uten pause
      window._pizzatidSchedule=null;
      S.poolishPauseH=0; const vBase=scorePizzatidWindows(stepsForAnchor(anchor));
      const best=autoPoolishPause(); S.poolishPauseH=best; const vAuto=scorePizzatidWindows(stepsForAnchor(anchor));
      S.poolishPauseH=0;
      return {
        bakeUnchanged: iso(a[a.length-1].at)===iso(c[c.length-1].at),
        pauseStepDur: pauseStep?pauseStep.dur:null,
        poolishStartsEarlierMin: firstDeltaMin,
        extraStep: c.length===a.length+2,   // pause + temperering
        temperMin,
        // Kald tid + temperering = de 12 timene som ble valgt. Legges
        // tempereringen oppå i stedet, sprekker denne.
        pausenBleIkkeLengre: (pauseStep&&temperMin!=null) ? (pauseStep.dur+temperMin)===720 : false,
        autoInRange: [6,12,18].includes(best),
        autoNotWorse: vAuto<=vBase
      };
    }""")
    ok33 = (
      r33['bakeUnchanged'] is True and
      r33['pauseStepDur'] == 720 - r33['temperMin'] and
      r33['pausenBleIkkeLengre'] is True and
      r33['poolishStartsEarlierMin'] == 720 and
      r33['extraStep'] is True and
      r33['autoInRange'] is True and
      r33['autoNotWorse'] is True
    )
    results.append(('poolish_kjoleskapspause_shifts_upstream_keeps_bake', ok33, r33))

    # v6.26: første gang (uten lagret valg) gjettes språket fra nettleser/telefon —
    # norsk (nb/nn/no) → norsk, ellers engelsk. Et lagret valg vinner alltid.
    r34 = page.evaluate("""() => {
      let saved=null; try{ saved=localStorage.getItem('pizzaLang'); }catch(e){}
      try{ localStorage.removeItem('pizzaLang'); }catch(e){}
      const out = {
        no_nb: detectDefaultLang(['nb-NO']),
        no_nn: detectDefaultLang(['nn']),
        no_plain: detectDefaultLang(['no']),
        en_us: detectDefaultLang(['en-US']),
        sv: detectDefaultLang(['sv-SE']),
        empty: detectDefaultLang(['']),
        secondaryNo: detectDefaultLang(['en-US','nb-NO'])
      };
      try{ localStorage.setItem('pizzaLang','en'); }catch(e){}
      out.savedWins = detectDefaultLang(['nb-NO']);
      try{ if(saved) localStorage.setItem('pizzaLang',saved); else localStorage.removeItem('pizzaLang'); }catch(e){}
      return out;
    }""")
    ok34 = (
      r34['no_nb'] == 'no' and r34['no_nn'] == 'no' and r34['no_plain'] == 'no' and
      r34['en_us'] == 'en' and r34['sv'] == 'en' and r34['empty'] == 'en' and
      r34['secondaryNo'] == 'no' and r34['savedWins'] == 'en'
    )
    results.append(('first_run_language_detection_norwegian_else_english_saved_wins', ok34, r34))

    # v6.37: Fokus-modus — det aktive steget i fullskjerm med stor skrift, for
    # telefonen på benken. Åpner på FØRSTE ikke-avhakede steg (ikke toppen),
    # viser understeg (avhakbare, delt fremdrift med tidsplanen), «Ferdig» haker
    # av + hopper til neste ikke-avhakede, «Forrige» blar tilbake, og lukk skjuler
    # overlegget. Vi speiler tidsplanen: har steget understeg viser vi dem i
    # stedet for desc (ingen dobbeltekst).
    r35 = page.evaluate("""() => {
      resetTestState();
      S.type='napoletana'; S.method='standard'; S.mel=500; S.hydro=65; S.cold=24;
      S.mode='end'; S.temp=22; S.gjaer='torr';
      window._checked = new Set(); window._checkedSubsteps = new Set();
      mobShowTab('plan'); mobGen();
      const total = (window._steps||[]).length;

      // hak av steg 0 -> Fokus skal åpne på steg 1 (første ikke-avhakede).
      if(window._checked.add) window._checked.add(stepSig(window._steps[0]));
      openFocus();
      const ov = document.getElementById('focus-overlay');
      const openedIdx = window._focusIdx;
      const shown = ov ? ov.style.display : 'none';
      const bodyTxt = (document.getElementById('focus-body').textContent)||'';
      const hasStepCounter = /STEG\\s+\\d+\\s+AV\\s+\\d+/.test(bodyTxt);

      // understeg vises og er avhakbare i fokus (delt _checkedSubsteps).
      const curStep = window._steps[window._focusIdx];
      const hasSubs = !!(curStep.substeps && curStep.substeps.length);
      const subsBefore = window._checkedSubsteps.size;
      if(hasSubs) focusToggleSubstep(0);
      const subsAfter = window._checkedSubsteps.size;

      // desc vises IKKE i tillegg når understeg finnes (ingen dobbeltekst).
      const focusBodyHtml = document.getElementById('focus-body').innerHTML;
      const descDup = hasSubs && focusBodyHtml.includes('font-size:19px;line-height:1.45');

      // v0.692 (skisse B): kommende steg vises som tappbar «Kommer»-stabel, og
      // focusGoto hopper til et valgt steg.
      const hasComingStack = /focusGoto\\(/.test(focusBodyHtml) && (bodyTxt.includes('Kommer') || bodyTxt.includes('Coming up'));
      const gotoTarget = Math.min(total-1, window._focusIdx+2);
      focusGoto(gotoTarget);
      const gotoWorks = window._focusIdx === gotoTarget;
      focusGoto(openedIdx); // tilbake til utgangspunktet før resten av navigasjonstesten

      // «Ferdig» haker av dette steget og hopper til neste ikke-avhakede.
      const beforeDone = window._focusIdx;
      focusMarkDone();
      const markedDone = !!(window._checked.has(stepSig(window._steps[beforeDone])) || window._checked.has(beforeDone));
      const advanced = window._focusIdx > beforeDone;

      // «Forrige» blar tilbake.
      const beforePrev = window._focusIdx;
      focusPrev();
      const wentBack = window._focusIdx === beforePrev - 1;

      closeFocus();
      const closed = document.getElementById('focus-overlay').style.display === 'none';

      // Fokus-knappen finnes i statuslinja.
      const hasFocusBtn = /onclick="openFocus\\(\\)"/.test(document.getElementById('mob-plan-content').innerHTML);

      resetTestState();
      return { total, openedIdx, shown, hasStepCounter, hasSubs, subsBefore, subsAfter,
               descDup, hasComingStack, gotoWorks, markedDone, advanced, wentBack, closed, hasFocusBtn };
    }""")
    ok35 = (
      r35['total'] > 2 and r35['openedIdx'] == 1 and r35['shown'] == 'flex' and
      r35['hasStepCounter'] and r35['hasSubs'] and
      r35['subsAfter'] == r35['subsBefore'] + 1 and r35['descDup'] is False and
      r35['hasComingStack'] and r35['gotoWorks'] and
      r35['markedDone'] and r35['advanced'] and r35['wentBack'] and
      r35['closed'] and r35['hasFocusBtn']
    )
    results.append(('focus_mode_opens_on_next_step_substeps_checkable_nav_and_close', ok35, r35))

    # v6.40: å bytte fra PC til mobil i farten ga blank skjerm — setLayout('mob')
    # aktiverte mobil-layouten og en fane, men rendret aldri fanens innhold (særlig
    # Planlegging/wizarden). Oppstarten gjorde det via wizEnterSettingsTab(); den
    # løpende byttingen gjorde det ikke. Nå rendrer setLayout den aktive fanen, så
    # skjermen har innhold uansett hvordan man havner i mobilvisning.
    r36 = page.evaluate("""() => {
      resetTestState();
      // start i PC-modus, som en bruker som har valgt PC
      document.body.classList.remove('mob-mode'); document.body.classList.add('pc-mode');
      window._wizEnteredOnce=false; window._restoredSetup=false;
      try{ setLayout('pc'); }catch(e){}
      // bytt til mobil slik «Til mobil»-knappen gjør
      try{ setLayout('mob'); }catch(e){ return {err:String(e)}; }
      const isMob=document.body.classList.contains('mob-mode');
      const activeScr=document.querySelector('.mob-screen.active');
      const activeId=activeScr?activeScr.id:null;
      const txtLen=activeScr?(activeScr.innerText||'').trim().length:-1;
      // fanen skal ha reelt innhold (ikke blank)
      const hasContent=txtLen>20;
      resetTestState();
      return { isMob, activeId, txtLen, hasContent };
    }""")
    ok36 = (r36.get('isMob') is True and r36.get('activeId') is not None
            and r36.get('hasContent') is True)
    results.append(('switch_pc_to_mobile_renders_active_tab_not_blank', ok36, r36))

    # v0.641: iOS' datofelt i Smart-plan har en innebygd «tøm»-knapp. Tømmer man
    # feltet ble det stående blankt. Nå fyller onchange->betaEnsureDate() alltid
    # tilbake en fornuftig standard-dato, så feltet aldri står tomt.
    r37 = page.evaluate("""() => {
      const d=document.getElementById('mob-beta-ed');
      if(!d) return {noField:true};
      d.value='2026-01-02';                       // en kjent verdi
      // simuler iOS-tømming: tom verdi + change
      d.value=''; betaEnsureDate();
      const refilled=d.value;
      // og at standarden er en gyldig dato
      const valid=!isNaN(new Date(refilled+'T19:00').getTime());
      return { refilled, notBlank: refilled!=='', valid };
    }""")
    ok37 = (r37.get('notBlank') is True and r37.get('valid') is True)
    results.append(('smartplan_clearing_date_refills_default_not_blank', ok37, r37))

    # v0.642: deiger er private per bruker. Man ser egne + delte (+ eldre uten
    # eier). Egne har «del med alle»-bryter; andres delte er kun se/kopier (ingen
    # slett/favoritt/bryter), og åpnes som KOPI. Admin/eier-vaktene ligger i
    # backend; her sjekkes at UI-en gjenspeiler eierskap riktig.
    r38 = page.evaluate("""() => {
      const _origFetch=window.fetchBakes;
      let _origUser=null; try{ _origUser=localStorage.getItem('pizzaUser'); }catch(e){}
      localStorage.setItem('pizzaUser', JSON.stringify({id:'user-A',name:'Rune'}));
      const cfg={type:'napoletana',method:'standard',mel:500,hydro:65,cold:24,temp:22,gjaer:'torr'};
      const mk=(id,ownerId,shared,status)=>({id,name:id,status:status||'active',favorite:false,ownerId,shared,config:cfg,anchorMode:'start',anchorISO:new Date(2026,6,31,19).toISOString(),savedBy:'X',checkedSteps:[],checkedIngredients:[],checkedSubsteps:[]});
      const list=[ mk('mine-priv','user-A',false,'active'), mk('mine-shared','user-A',true,'active'),
                   mk('other-priv','user-B',false,'active'), mk('other-shared','user-B',true,'active'),
                   mk('legacy',null,false,'finished') ];
      window.fetchBakes=async()=>list;
      const q=bakeAuthQuery();
      // v0.872: ferdige kort er kollapset — åpne legacy-kortet så knappene males.
      window._openFerdige=new Set(['legacy']);
      const d=document.createElement('div'); d.id='t-priv-deiger'; document.body.appendChild(d);
      return renderBaksterPanel('t-priv-deiger').then(()=>{
        const html=d.innerHTML;
        const out={
          q,
          myShareToggle: html.includes('Privat — del med alle'),
          myStar: /toggleFavorite\\('mine-priv'/.test(html),
          mySharedMakePrivate: html.includes('gjør privat'),
          otherPrivHidden: !html.includes('other-priv'),         // andres PRIVATE vises ikke i UI (stub gir alle, men bakeIsMine styrer seksjon; other-priv havner i delt-seksjon likevel? nei — den er ikke min og ikke delt)
          otherSharedShown: html.includes('other-shared'),
          otherNoDelete: !/deleteBakeConfirm\\('other-shared'\\)/.test(html),
          otherNoShareToggle: !/toggleShareBake\\('other-shared'/.test(html),
          sharedSection: html.includes('Delt med alle'),
          legacyManageable: /deleteBakeConfirm\\('legacy'\\)/.test(html),
        };
        d.remove();
        window._openFerdige=new Set();
        window.fetchBakes=_origFetch;
        try{ if(_origUser===null) localStorage.removeItem('pizzaUser'); else localStorage.setItem('pizzaUser',_origUser); }catch(e){}
        return out;
      });
    }""")
    ok38 = (r38.get('q')=='?userId=user-A' and r38.get('myShareToggle') and r38.get('myStar')
            and r38.get('mySharedMakePrivate') and r38.get('otherSharedShown')
            and r38.get('otherNoDelete') and r38.get('otherNoShareToggle')
            and r38.get('sharedSection') and r38.get('legacyManageable'))
    results.append(('deiger_private_per_user_with_share_toggle_and_view_only_shared', ok38, r38))

    # v0.644: nytt XXL-skriftnivå øverst i skalaen (zoom 1.6). Sjekk at nivået er
    # koblet opp hele veien: FS_LEVELS/FS_ZOOM, klasse, currentFontLevel, at
    # stepperen går xlarge→xxlarge og stopper der, og at segment-kontrollen har
    # fire valg.
    r39 = page.evaluate("""() => {
      const orig=currentFontLevel();
      const out={ levels:FS_LEVELS.slice(), zoom:FS_ZOOM['xxlarge'],
                  segCount:document.querySelectorAll('#mob-fs-seg .o').length };
      setFontSize('xxlarge');
      out.hasClass=document.body.classList.contains('fs-xxlarge');
      out.cur=currentFontLevel();
      // stepper: xlarge → xxlarge, og stopp på xxlarge (ikke forbi)
      setFontSize('xlarge'); stepFontSize(1); out.steppedTo=currentFontLevel();
      stepFontSize(1); out.cappedAt=currentFontLevel();
      setFontSize(orig);
      return out;
    }""")
    ok39 = (r39.get('levels')==['normal','large','xlarge','xxlarge'] and r39.get('zoom')==1.6
            and r39.get('hasClass') is True and r39.get('cur')=='xxlarge'
            and r39.get('steppedTo')=='xxlarge' and r39.get('cappedAt')=='xxlarge'
            and r39.get('segCount')==4)
    results.append(('xxl_font_level_wired_through_scale_stepper_and_control', ok39, r39))

    # v0.646: Smart-plan-velgeren bygget om — klokke og dato som to LIKE store kort
    # (.beta-field), hver med en egen formatert etikett (.beta-field-val: «19:00» /
    # «lør 1. aug») og en gjennomsiktig native-velger (.beta-field-input) oppå.
    # Sjekk struktur + at etikettene synces fra input-verdiene, inkl. dato-format.
    r40 = page.evaluate("""() => {
      const t=document.getElementById('mob-beta-et'), d=document.getElementById('mob-beta-ed');
      if(!t||!d) return {missing:true};
      const _lang=window._lang; window._lang='no';
      t.value='07:30'; d.value='2026-08-03'; betaSyncFieldLabels();  // 2026-08-03 = mandag
      const out={
        fields:document.querySelectorAll('.beta-field').length,
        vals:document.querySelectorAll('.beta-field .beta-field-val').length,
        inputs:document.querySelectorAll('.beta-field .beta-field-input').length,
        timeLabel:document.getElementById('mob-beta-et-disp').textContent,
        dateLabel:document.getElementById('mob-beta-ed-disp').textContent,
      };
      // begge kortene deler samme klasse -> lik boks-styling
      window._lang=_lang;
      return out;
    }""")
    ok40 = (r40.get('fields')==2 and r40.get('vals')==2 and r40.get('inputs')==2
            and r40.get('timeLabel')=='07:30' and r40.get('dateLabel')=='man 3. aug')
    results.append(('smartplan_picker_equal_cards_with_formatted_labels', ok40, r40))

    # v0.648: pizzatype-pillene var hardkodet norsk («Ingen elting») også i engelsk
    # modus. Nå språktilpasses de via tnShort på både mobil (mobPillGroup) og PC
    # (#gtype i syncStaticI18nUI): «Ingen elting»→«No-knead», «Langpanne»→«Sheet pan».
    r41 = page.evaluate("""() => {
      const _lang=window._lang;
      const read=()=>({
        mob:[...document.querySelectorAll('#mob-gtype .pill')].map(e=>e.textContent.replace('✓','').trim()),
        pc:[...document.querySelectorAll('#gtype .pill')].map(e=>e.textContent.trim())
      });
      window._lang='en'; try{mobPillGroup('mob-gtype','type')}catch(e){}; try{syncStaticI18nUI()}catch(e){}; const en=read();
      window._lang='no'; try{mobPillGroup('mob-gtype','type')}catch(e){}; try{syncStaticI18nUI()}catch(e){}; const no=read();
      window._lang=_lang; try{mobPillGroup('mob-gtype','type')}catch(e){}; try{syncStaticI18nUI()}catch(e){}
      return {en, no};
    }""")
    ok41 = ('No-knead' in r41['en']['mob'] and 'No-knead' in r41['en']['pc']
            and 'Sheet pan' in r41['en']['mob'] and 'Neapolitan' in r41['en']['pc']
            and 'Ingen elting' not in r41['en']['mob'] and 'Ingen elting' not in r41['en']['pc']
            and 'Ingen elting' in r41['no']['mob'] and 'Ingen elting' in r41['no']['pc'])
    results.append(('pizza_type_pills_localized_in_english_and_norwegian', ok41, r41))

    # v0.649: også gjærtype/kjøkkenmaskin/ovntype-pillene språktilpasses. PC-ovn
    # beholder temperaturen i etiketten («Pizza oven (430–450°C)»).
    r42 = page.evaluate("""() => {
      const _lang=window._lang;
      const g=sel=>[...document.querySelectorAll(sel)].map(e=>e.textContent.replace('✓','').trim());
      const snap=()=>{ ['gjaer','kjokkenmaskin','oven'].forEach(k=>{const id=k==='gjaer'?'mob-ggj':k==='kjokkenmaskin'?'mob-gkm':'mob-govn'; try{mobPillGroup(id,k)}catch(e){}}); try{syncStaticI18nUI()}catch(e){};
        return {mobGj:g('#mob-ggj .pill'),mobOvn:g('#mob-govn .pill'),pcKm:g('#gkm .pill'),pcOvn:g('#govn .pill')}; };
      window._lang='en'; const en=snap();
      window._lang='no'; const no=snap();
      window._lang=_lang; snap();
      return {en,no};
    }""")
    ok42 = (r42['en']['mobGj']==['Dry yeast','Fresh yeast']
            and r42['en']['mobOvn']==['Pizza oven','Regular oven']
            and 'Manual kneading' in r42['en']['pcKm']
            and r42['en']['pcOvn']==['Pizza oven (430–450°C)','Regular oven (max 250°C)']
            and r42['no']['mobGj']==['Tørrgjær','Fersk gjær']
            and r42['no']['pcOvn']==['Pizzaovn (430–450°C)','Vanlig ovn (maks 250°C)'])
    results.append(('yeast_machine_oven_pills_localized_pc_oven_keeps_temp', ok42, r42))

    # v0.772: «Finn oppskriften» var grå (--forno-border, #e0d3b5) til du hadde
    # rørt tid eller dato. Meldt inn som «skifter ikke farge» — og målingen ga
    # noe verre enn det: den skifter, og glemmer det igjen. renderBetaPanel()
    # nullstiller _betaTouched hver gang fanen åpnes, så
    #   ankomst grå → sett dato oransje → bytt fane og tilbake → grå igjen,
    # med datoen fortsatt satt. Målt 0 aksentflater av 35 før søk.
    #
    # Knappen har hele tiden vært trykkbar, og feltene har alltid hatt gyldige
    # verdier. Grå på en knapp som virker er ikke et hint — det er samme farge
    # alle andre grensesnitt bruker for «denne gjør ingenting».
    #
    # Testen sjekker den ferdige FARGEN, ikke inline-style-strengen: den gamle
    # varianten leste btn.style.background og ville ikke merket at
    # --forno-border og --forno-accent byttet verdi.
    r43 = page.evaluate("""async () => {
      const vent=()=>new Promise(r=>setTimeout(r,120));
      const _lang=window._lang; window._lang='no'; setLayout('mob');
      try{
        mobShowTab('beta'); await vent();
        const tf=document.getElementById('mob-beta-et-field'),
              df=document.getElementById('mob-beta-ed-field'),
              btn=document.getElementById('mob-beta-search-btn');
        if(!tf||!df||!btn) return {missing:true};
        const rot=getComputedStyle(document.body);
        const aksent=rot.getPropertyValue('--forno-accent').trim();
        const kant=rot.getPropertyValue('--forno-border').trim();
        const hex=s=>{const m=s.match(/\\d+/g); return m?'#'+m.slice(0,3).map(n=>(+n).toString(16).padStart(2,'0')).join(''):s;};
        const st=()=>({tA:tf.classList.contains('is-active'),
                       anyDone: tf.classList.contains('is-done')||df.classList.contains('is-done'),
                       bg:hex(getComputedStyle(btn).backgroundColor)});
        window._betaTouched={time:false,date:false}; betaUpdateGuide(); const s0=st();
        window._betaTouched={time:true,date:false}; betaUpdateGuide(); const sTime=st();
        // Det avgjørende tilfellet: fanen åpnes på nytt med datoen fortsatt satt.
        document.getElementById('mob-beta-ed').value='2026-08-12';
        mobShowTab('plan'); await vent(); mobShowTab('beta'); await vent();
        const sRetur=st();
        const noCheckmarkEls = !document.querySelector('.beta-done');
        return {s0,sTime,sRetur,noCheckmarkEls,aksent,kant,
                erAlltidAksent:[s0,sTime,sRetur].every(s=>s.bg===aksent),
                aldriKantfarge:[s0,sTime,sRetur].every(s=>s.bg!==kant)};
      } finally { window._lang=_lang; }
    }""")
    ok43 = (
      not r43.get('missing') and
      r43.get('erAlltidAksent') is True and    # aldri disabled-drakt, uansett tilstand
      r43.get('aldriKantfarge') is True and
      r43['s0']['tA'] is True and              # «start her»-glødet bærer veiledningen
      r43['s0']['anyDone'] is False and
      r43.get('noCheckmarkEls') is True        # ✓-haka fortsatt borte
    )
    results.append(('smartplan_find_button_never_wears_disabled_grey', ok43, r43))

    # v0.653: Deiger flyttet inn i «Mer» (tidligere «Info»). Fire faner igjen,
    # Deiger-innholdet bor øverst i Mer-fanen (#mob-tips), og Mer-fanen får en
    # teller-badge når du har aktive deiger.
    r44 = page.evaluate("""() => {
      try{ syncI18nUI(); }catch(e){}
      const _lang=window._lang;
      const out={
        baksterInTabs: MOB_TABS.includes('bakster'),
        noBaksterTab: !document.getElementById('mob-tab-bakster'),
        noBaksterScreen: !document.getElementById('mob-bakster'),
        merTab: !!document.getElementById('mob-tab-tips'),
        deigerInMer: !!document.querySelector('#mob-tips #mob-bakster-content'),
      };
      window._lang='no'; out.labelNo=t('tab_tips');
      window._lang='en'; out.labelEn=t('tab_tips');
      window._lang=_lang;
      window._activeDeigCount=3; updateMerTabBadge();
      const badge=document.getElementById('mob-tab-mer-badge');
      out.badge3 = !!badge && badge.textContent==='3' && badge.style.display==='block';
      window._activeDeigCount=0; updateMerTabBadge();
      out.badge0hidden = !!badge && badge.style.display==='none';
      return out;
    }""")
    ok44 = (r44.get('baksterInTabs') is False and r44.get('noBaksterTab') and r44.get('noBaksterScreen')
            and r44.get('merTab') and r44.get('deigerInMer')
            and r44.get('labelNo')=='Mer' and r44.get('labelEn')=='More'
            and r44.get('badge3') and r44.get('badge0hidden'))
    results.append(('deiger_moved_into_mer_tab_with_active_count_badge', ok44, r44))

    # v0.654: Smart-plan-søket viste hardkodede norske metodenavn («Langtidsdeig»
    # osv.) også i engelsk modus. Nå er kandidat-etikettene språktilpasset. Parvis
    # sjekk: samme scenario — norsk viser et norsk-only metodenavn, engelsk gjør IKKE.
    r45 = page.evaluate("""() => {
      const _lang=window._lang;
      const realNow=Date.now;
      // Samme pinnede stramme-fredag-scenario som Kveldsdeig-testen, så et
      // OVERSETTBART metodenavn vinner (ikke Poolish/Biga som er like i begge språk).
      Date.now=()=>new Date(2026,6,30,20,0,0).getTime();
      try{
        try{ if(!window._pizzatidSchedule) window._pizzatidSchedule=defaultPizzatidSchedule(); }catch(e){}
        const anchor=new Date(2026,6,31,19,0,0);
        window._lang='no'; const noTop=searchAllMethods(anchor)[0].label;
        window._lang='en'; const enTop=searchAllMethods(anchor)[0].label;
        window._lang='no'; const regNo=mN('kveld');
        window._lang='en'; const regEn=mN('kveld');
        return {noTop, enTop, regNo, regEn};
      } finally { Date.now=realNow; window._lang=_lang; }
    }""")
    # v0.833: fasiten er registeret (mN), ikke to literaler — testen maaler
    # fortsatt at etiketten FOELGER spraaket, men overlever et navnebytte.
    ok45 = (r45.get('noTop')==r45.get('regNo') and r45.get('enTop')==r45.get('regEn')
            and r45.get('noTop')!=r45.get('enTop'))
    results.append(('smartplan_method_suggestion_labels_localized', ok45, r45))

    # v0.655: Tidsplan er «tom» til brukeren har gjort et reelt valg. Uten et valg
    # (window._planChosen falsy) tegner mobGen et guide-tomt-state med to innganger
    # (Smart-plan → beta, Planlegg selv → settings) i stedet for en default-plan.
    # Fullført valg (f.eks. wizFinish) fyller planen med faktiske steg.
    r46 = page.evaluate("""() => {
      const _lang=window._lang, _chosen=window._planChosen, _step=window._steps;
      try{
        // (a) ikke valgt → tomt state, ingen default-plan, _steps nullstilt
        window._planChosen=false;
        window._lang='no';
        mobShowTab('plan');
        const html=document.getElementById('mob-plan-content').innerHTML;
        const emptyShown = !!document.getElementById('mob-plan-empty');
        const linksToBeta = html.includes("mobShowTab('beta')");
        const linksToSettings = html.includes("mobShowTab('settings')");
        const stepsCleared = window._steps===null;
        const gateInGen = mobGen.toString().includes('_planChosen');
        // (b) språktilpasset tomt state
        window._lang='en'; mobGen();
        const enEmpty = (document.getElementById('mob-plan-empty')||{}).textContent||'';
        // (c) fullført valg → faktisk plan, tomt-state borte
        window._lang='no';
        window._planChosen=true;
        mobGen();
        const planFilled = !document.getElementById('mob-plan-empty')
          && document.getElementById('mob-plan-content').innerHTML.length > 200
          && Array.isArray(window._steps) && window._steps.length>0;
        // (d) wizFinish setter flagget
        window._planChosen=false;
        wizFinish();
        const finishSetsChosen = window._planChosen===true;
        return {emptyShown, linksToBeta, linksToSettings, stepsCleared, gateInGen, enEmpty, planFilled, finishSetsChosen};
      } finally {
        window._lang=_lang; window._planChosen=_chosen; window._steps=_step;
      }
    }""")
    ok46 = (r46.get('emptyShown') and r46.get('linksToBeta') and r46.get('linksToSettings')
            and r46.get('stepsCleared') and r46.get('gateInGen')
            and 'No schedule yet' in r46.get('enEmpty','')
            and r46.get('planFilled') and r46.get('finishSetsChosen'))
    results.append(('tidsplan_empty_until_choice_then_guides_to_two_entries', ok46, r46))


def _atferd_3(page, results):

    # v0.656 testet «Vis/Skjul»-veksleren paa «Naar er du ledig?»: den hadde en
    # statisk norsk «Vis ▾» i HTML som bare ble spraaktilpasset ved foerste
    # trykk, saa engelske brukere saa «VIS».
    #
    # v0.799 flyttet ukedagene ut av Smart-plan og inn i en egen boks, og da
    # forsvant selve veksleren - det er ingenting aa folde ut lenger. Laerdommen
    # gjelder fortsatt, saa testen er flyttet med innholdet: de NYE statiske
    # etikettene (boksens tittel, raden i Mer, raden i PC-menyen, hjelpeteksten)
    # maa vaere paa riktig spraak ved foerste visning, ikke foerst etter at du
    # har roert dem.
    r47 = page.evaluate("""() => {
      const _lang=window._lang;
      const t=id=>{ const e=document.getElementById(id); return e?e.textContent:null; };
      try{
        setLang('en');
        const en={tittel:t('pizzatid-modal-tittel'), mer:t('mer-tilbud-pizzatid'),
                  pc:t('pc-menu-pizzatid'), hjelp:t('mob-pizzatid-help'),
                  lagre:t('mob-pizzatid-save')};
        setLang('no');
        const no={tittel:t('pizzatid-modal-tittel'), mer:t('mer-tilbud-pizzatid'),
                  pc:t('pc-menu-pizzatid'), hjelp:t('mob-pizzatid-help'),
                  lagre:t('mob-pizzatid-save')};
        return {en, no};
      } finally { setLang(_lang); }
    }""")
    _en, _no = r47.get('en') or {}, r47.get('no') or {}
    ok47 = (all(_en.get(k) and _no.get(k) for k in ['tittel','mer','pc','hjelp','lagre'])
            and 'free' in _en['tittel'].lower() and 'ledig' in _no['tittel'].lower()
            and 'free' in _en['mer'].lower()    and 'ledig' in _no['mer'].lower()
            and 'free' in _en['pc'].lower()     and 'ledig' in _no['pc'].lower()
            # Hjelpeteksten navngir begge stedene tiden brukes - «her» ble feil
            # da boksen flyttet ut av Smart-plan.
            and 'Smart plan' in _en['hjelp'] and 'warns' in _en['hjelp']
            and 'Smart-plan' in _no['hjelp'] and 'varsler' in _no['hjelp']
            and _en['lagre'] != _no['lagre'])
    results.append(('free_time_box_is_localized_from_first_render', ok47, r47))

    # v0.657: det doble Deiger-inngangspunktet på mobil er fjernet. 🍽️-ikonet i
    # topplinja (mob-active-deiger-btn) er borte; aktive deiger vises kun via
    # Mer-fanens teller-badge. refreshDeigerBanner må fortsatt oppdatere badgen
    # uten å røre det fjernede ikonet, og jumpToDeiger (brukt fra plan-knappen)
    # skal fortsatt finnes.
    r48 = page.evaluate("""() => {
      const noTopbarIcon = !document.getElementById('mob-active-deiger-btn')
        && !document.getElementById('mob-active-deiger-count');
      const bannerNoIconRef = !refreshDeigerBanner.toString().includes('mob-active-deiger-btn');
      const merBadgeStillDriven = refreshDeigerBanner.toString().includes('updateMerTabBadge');
      const jumpStillExists = typeof window.jumpToDeiger==='function';
      // Mer-badgen fungerer fortsatt som eneste teller
      window._activeDeigCount=2; updateMerTabBadge();
      const badge=document.getElementById('mob-tab-mer-badge');
      const badgeWorks = !!badge && badge.textContent==='2' && badge.style.display==='block';
      window._activeDeigCount=0; updateMerTabBadge();
      const badgeHides = !!badge && badge.style.display==='none';
      return {noTopbarIcon, bannerNoIconRef, merBadgeStillDriven, jumpStillExists, badgeWorks, badgeHides};
    }""")
    ok48 = (r48.get('noTopbarIcon') and r48.get('bannerNoIconRef') and r48.get('merBadgeStillDriven')
            and r48.get('jumpStillExists') and r48.get('badgeWorks') and r48.get('badgeHides'))
    results.append(('mobile_deiger_topbar_icon_removed_mer_badge_is_single_entry', ok48, r48))

    # v0.658: versjonsnummeret i topplinja (mob-name-version) er klikkbart og
    # åpner «Hva er nytt»-endringsloggen. Klikket må stoppe propagering så det
    # ikke også utløser topplinje-tittelens goToEntryFork. Modalen skal fylles
    # med CHANGELOG-innhold og vises.
    r49 = page.evaluate("""() => {
      const ver=document.getElementById('mob-name-version');
      const wiredToChangelog = !!ver && (ver.getAttribute('onclick')||'').includes('openChangelogModal');
      const stopsProp = !!ver && (ver.getAttribute('onclick')||'').includes('stopPropagation');
      const isButton = !!ver && ver.getAttribute('role')==='button' && ver.getAttribute('tabindex')==='0';
      // åpne modalen og sjekk at den fylles + vises
      closeChangelogModal();
      openChangelogModal();
      const modal=document.getElementById('changelog-modal');
      const body=document.getElementById('changelog-modal-body');
      const shown = !!modal && modal.style.display==='flex';
      const hasLatest = !!body && body.innerHTML.includes('v'+CHANGELOG[0].v);
      closeChangelogModal();
      const closes = !!modal && modal.style.display==='none';
      return {wiredToChangelog, stopsProp, isButton, shown, hasLatest, closes};
    }""")
    ok49 = (r49.get('wiredToChangelog') and r49.get('stopsProp') and r49.get('isButton')
            and r49.get('shown') and r49.get('hasLatest') and r49.get('closes'))
    results.append(('version_number_clickable_opens_changelog', ok49, r49))

    # v0.680: kald-spaken går nå til 120t (5 døgn) — sterke mel (Manitoba Oro,
    # W340–390) tåler reelt lange kald-gjæringer, så taket er hevet fra 78 til 120.
    # Invarianten holder: COLD_MAX === sterkeste mels ferm.mx (nå 120). Eldre,
    # høyere oppsett klampes fortsatt ned ved restore, og steg-knappen stopper på
    # COLD_MAX. Overmodnings-varselet (96t total) er den ærlige bremsen i 96–120-sona.
    r50 = page.evaluate("""() => {
      const _cold=S.cold, _saved=null;
      try{
        const pcMax=document.getElementById('csl').getAttribute('max');
        const mobMax=document.getElementById('mob-csl').getAttribute('max');
        const strongestFerm=Math.max(...MELTYPER.map(m=>m.ferm.mx));
        const capMatchesStrongest = (COLD_MAX===strongestFerm) && pcMax==='120' && mobMax==='120';
        // steg-knappen klamper ved COLD_MAX
        S.cold=120; stepColdWiz(1); const stepClamped=S.cold;
        // restore klamper ned et eldre, for høyt oppsett
        const orig=localStorage.getItem('pizzaSetup');
        localStorage.setItem('pizzaSetup', JSON.stringify({cold:200}));
        restoreSetup(); const restoreClamped=S.cold;
        if(orig===null) localStorage.removeItem('pizzaSetup'); else localStorage.setItem('pizzaSetup',orig);
        return {pcMax, mobMax, strongestFerm, COLD_MAX, capMatchesStrongest, stepClamped, restoreClamped};
      } finally { S.cold=_cold; }
    }""")
    ok50 = (r50.get('capMatchesStrongest') and r50.get('COLD_MAX')==120
            and r50.get('strongestFerm')==120 and r50.get('stepClamped')==120
            and r50.get('restoreClamped')==120)
    results.append(('cold_ferment_slider_capped_at_strongest_flour_120h', ok50, r50))

    # v0.660: endringsloggen er tospråklig. Hver entry har d_en + changes_en med
    # like mange punkter som den norske, og buildChangelogHTML velger språk etter
    # window._lang (norsk fallback). Sjekk at engelsk modus faktisk viser engelsk.
    r51 = page.evaluate("""() => {
      const _lang=window._lang;
      try{
        const allBilingual = CHANGELOG.every(e =>
          typeof e.d_en==='string' && e.d_en.length>0 &&
          Array.isArray(e.changes_en) && e.changes_en.length===e.changes.length &&
          e.changes_en.every(c=>typeof c==='string' && c.length>0));
        const count = CHANGELOG.length;
        window._lang='en'; const enHtml=buildChangelogHTML();
        window._lang='no'; const noHtml=buildChangelogHTML();
        const top=CHANGELOG[0];
        const enShowsEnglish = enHtml.includes(top.changes_en[0]) && !enHtml.includes(top.changes[0]);
        const noShowsNorwegian = noHtml.includes(top.changes[0]);
        const langAware = buildChangelogHTML.toString().includes('changes_en');
        return {allBilingual, count, enShowsEnglish, noShowsNorwegian, langAware};
      } finally { window._lang=_lang; }
    }""")
    # v0.827: terskelen var >=190 («fila er ikke amputert»). Månedsrutinen
    # kondenserer nå eldre måneder til samleposter (detaljene bor tapsfritt i
    # CHANGELOG-ARKIV.md), så antallet SKAL synke ved månedsskiftene. Gulvet
    # senkes til et strukturelt minimum: minst inneværende + forrige måneds
    # detaljposter pluss samleposter er alltid godt over 30; under det er noe
    # reelt galt (feilkjørt rydding, avkuttet fil).
    ok51 = (r51.get('allBilingual') and r51.get('count')>=30
            and r51.get('enShowsEnglish') and r51.get('noShowsNorwegian') and r51.get('langAware'))
    results.append(('changelog_is_bilingual_and_language_aware', ok51, r51))

    # v0.661: Smart-plan foreslo umulige deiger. Scenario: kl. 18:18, bake kl.
    # 19:00 samme dag (~1t fram) → ingen deig kan startes nå. Før: en ~145t
    # poolish som skulle startet 6 dager siden havnet øverst med grønn ✅, og
    # «No registered flour covers this». Nå: (a) ingen kandidat overstiger det
    # sterkeste melet (alle har et dekkende mel), og (b) når alt er umulig, står
    # den som starter NÆRMEST nå øverst — ikke den lengste fortidsdeigen.
    r52 = page.evaluate("""() => {
      const _lang=window._lang, realNow=Date.now;
      Date.now=()=>new Date(2026,7,1,18,18,0).getTime();
      try{
        if(!window._pizzatidSchedule) window._pizzatidSchedule=defaultPizzatidSchedule();
        const anchor=new Date(2026,7,1,19,0,0);
        const pool=searchAllMethods(anchor);
        const top=pool[0];
        const flourMax=Math.max(...MELTYPER.map(m=>m.ferm.mx));
        // fix (a): ingen kandidat overstiger sterkeste mel (120t) — dreper 145t-bugen
        const noneExceedFlourMax=pool.every(c=>c.totalHrs<=flourMax);
        // fix (b): blant kandidatene med færrest konflikter starter toppen nærmest nå
        const minViol=top.violations;
        const sameViol=pool.filter(c=>c.violations===minViol);
        const topStart=new Date(top.startIso).getTime();
        const topStartsClosest=sameViol.every(c=>new Date(c.startIso).getTime()<=topStart);
        // v0.853: flourMax-vakten fulgte kandidatgenereringen til steps.js
        // (smartKandidater); fallback-rangeringen er fortsatt searchAllMethods' jobb.
        const guardWired=smartKandidater.toString().includes('flourMax') && searchAllMethods.toString().includes('usingFallback');
        // kort deig får «alle mel passer», ikke skremmende «ingen mel dekker»
        const shortMsgFixed=renderResultBlock.toString().includes('Any flour works');
        return {count:pool.length, noneExceedFlourMax, topStartsClosest, guardWired, shortMsgFixed, topHrs:Math.round(top.totalHrs)};
      } finally { Date.now=realNow; window._lang=_lang; }
    }""")
    ok52 = (r52.get('noneExceedFlourMax') and r52.get('topStartsClosest')
            and r52.get('guardWired') and r52.get('shortMsgFixed'))
    results.append(('smartplan_never_suggests_flourless_or_past_start_combos', ok52, r52))

    # v0.662: alle varsler skal ha en tydelig «Ignorer»-knapp (ikke en diskré ✕).
    # Tidsplan-varslene bruker warningWrapHTML (skjuler + huskes i økta); Smart-
    # plan-varselet får sin egen selvskjulende «Ignorer». Ingen fysisk-grense-
    # advarsel gjøres om til «godta likevel» — kun skjuling.
    r53 = page.evaluate("""() => {
      const _lang=window._lang;
      try{
        window._lang='no';
        const html=warningWrapHTML('unittest-key-abc','<div><div>Test</div></div>');
        const hasIgnorer = html.includes('>Ignorer</button>') && html.includes('warn-dismiss-btn');
        const noBareX = !html.includes('>✕<');
        const wired = html.includes('dismissWarning(');
        dismissWarning(warnKey('unittest-key-abc'));
        const afterDismiss = warningWrapHTML('unittest-key-abc','<div><div>Test</div></div>')==='';
        window._lang='en';
        const enLabel = warningWrapHTML('unittest-key-en','<div><div>Test</div></div>').includes('>Ignore</button>');
        // Smart-plan-varselet har sin egen «Ignorer» som skjuler seg selv
        const src=renderResultBlock.toString();
        const smartHasIgnore = src.includes('data-smartwarn') && src.includes(\"style.display='none'\");
        return {hasIgnorer, noBareX, wired, afterDismiss, enLabel, smartHasIgnore};
      } finally { window._lang=_lang; }
    }""")
    ok53 = (r53.get('hasIgnorer') and r53.get('noBareX') and r53.get('wired')
            and r53.get('afterDismiss') and r53.get('enLabel') and r53.get('smartHasIgnore'))
    results.append(('all_warnings_have_clear_ignore_button', ok53, r53))

    # v0.663: Smart-plan default-dato er smart. Åpner du appen tidlig nok til at en
    # ekte deig rekker (≥8t margin til i dag kl. 18:00) → i dag. Ellers → i morgen
    # kl. 18:00. Same-dag på ettermiddagen ga «rare» resultater. Tidsfeltet
    # defaulter til 18:00 (samme som resten av appen).
    r54 = page.evaluate("""() => {
      const realNow=Date.now;
      const fmt=d=>{const p=n=>String(n).padStart(2,'0');return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate());};
      try{
        // A: tidlig morgen (08:00) → god margin → I DAG
        Date.now=()=>new Date(2026,7,3,8,0,0).getTime();
        const a=betaDefaultDate(), aExp=fmt(new Date(2026,7,3));
        // B: ettermiddag (16:00) → for kort tid → I MORGEN
        Date.now=()=>new Date(2026,7,3,16,0,0).getTime();
        const b=betaDefaultDate(), bExp=fmt(new Date(2026,7,4));
        // C: kveld etter 18 (20:00) → I MORGEN
        Date.now=()=>new Date(2026,7,3,20,0,0).getTime();
        const c=betaDefaultDate(), cExp=fmt(new Date(2026,7,4));
        // authored default (getAttribute) — .value kan være mutert av en tidligere test
        const timeDefault=document.getElementById('mob-beta-et').getAttribute('value');
        return {a,aExp,b,bExp,c,cExp,timeDefault};
      } finally { Date.now=realNow; }
    }""")
    ok54 = (r54.get('a')==r54.get('aExp') and r54.get('b')==r54.get('bExp')
            and r54.get('c')==r54.get('cExp') and r54.get('timeDefault')=='18:00')
    results.append(('smartplan_default_today_only_with_margin_else_tomorrow_1800', ok54, r54))

    # F13 (v0.664): «☰ Mer» flyttet lengst til høyre i tabbaren, byttet med
    # «🧭 Smart-plan». Ny visuell rekkefølge: Planlegging · Tidsplan · Smart-plan · Mer.
    r55 = page.evaluate("""() => {
      const order=[...document.querySelectorAll('.mob-tabbar .mob-tab')].map(el=>el.id.replace('mob-tab-',''));
      const merLast = order[order.length-1]==='tips';
      const betaBeforeMer = order.indexOf('beta') < order.indexOf('tips');
      // badgen skal fortsatt havne på Mer-fanen etter ombyttingen
      window._activeDeigCount=2; try{ updateMerTabBadge(); }catch(e){}
      const badge=document.getElementById('mob-tab-mer-badge');
      const badgeOnMer = !!badge && badge.closest('.mob-tab') && badge.closest('.mob-tab').id==='mob-tab-tips';
      window._activeDeigCount=0; try{ updateMerTabBadge(); }catch(e){}
      return {order, merLast, betaBeforeMer, badgeOnMer};
    }""")
    ok55 = (r55.get('order')==['settings','plan','beta','tips']
            and r55.get('merLast') and r55.get('betaBeforeMer') and r55.get('badgeOnMer'))
    results.append(('mer_tab_moved_rightmost_swapped_with_smartplan', ok55, r55))

    # F11 (v0.664): tips/why-paritet. Kontrakt: HVERT steg som har understeg må ha
    # en `why` (den pedagogiske «hvorfor dette steget»-teksten). Vokter alle
    # metode×type-kombinasjoner mot at et understeg-steg mangler why fremover.
    r56 = page.evaluate("""() => {
      const anchor=new Date(2026,7,10,18,0,0);
      const orig={type:S.type,method:S.method,poolishPauseH:S.poolishPauseH,poolishCold:S.poolishCold};
      const gaps=[];
      try{
        const types=['napoletana','newyork','langpanne','chicago','ingenelting'];
        const methods=['standard','hurtig','kveld','mania','poolish','biga'];
        for(const type of types){
          for(const method of methods){
            if(type==='ingenelting' && method!=='standard') continue;
            S.type=type; S.method=method; S.poolishPauseH=0;
            let steps;
            try{
              if(type!=='ingenelting' && method==='hurtig') steps=hurtigSteps(anchor).steps;
              else if(type!=='ingenelting' && method==='kveld') steps=kveldSteps(anchor).steps;
              else steps=rawSteps(anchor);
            }catch(e){ gaps.push(type+'/'+method+' ERROR '+e); continue; }
            steps.forEach((s,i)=>{
              const hasSub=Array.isArray(s.substeps)&&s.substeps.length>0;
              if(hasSub && (!s.why || !String(s.why).trim())) gaps.push(type+'/'+method+' #'+i+' '+(s.title||''));
            });
          }
        }
      } finally { S.type=orig.type;S.method=orig.method;S.poolishPauseH=orig.poolishPauseH;S.poolishCold=orig.poolishCold; }
      return {gapCount:gaps.length, gaps:gaps.slice(0,12)};
    }""")
    ok56 = (r56.get('gapCount')==0)
    results.append(('every_substep_bearing_step_has_a_why_all_methods', ok56, r56))

    # #7 (v0.665): biga-romhevingen i fixedFermOverheadHours rundes nå likt som
    # tidsplanen (rtB=Math.round(rt*1.5)) — så overgjærings-varselet og planen
    # regner samme tall, ikke et sub-minutt fra hverandre.
    r57 = page.evaluate("""() => {
      const orig={method:S.method,temp:S.temp,bigaH:S.bigaH};
      try{
        S.method='biga'; S.temp=23; S.bigaH=18;  // temp der rtM(60)*1.5 blir ikke-heltall
        const got=fixedFermOverheadHours('biga');
        const exp=S.bigaH + Math.round(rtM(60)*1.5)/60;
        const rounded=fixedFermOverheadHours.toString().includes('Math.round(rtM(60)*1.5)');
        return {got, exp, match:Math.abs(got-exp)<1e-9, rounded};
      } finally { S.method=orig.method;S.temp=orig.temp;S.bigaH=orig.bigaH; }
    }""")
    ok57 = (r57.get('match') and r57.get('rounded'))
    results.append(('biga_bulk_rise_rounded_consistently_in_overhead', ok57, r57))

    # (v0.672: F10 «Handleliste» fjernet etter brukertilbakemelding — testen borte.)

    # F8 (v0.666): søk/filter/sortering i Deiger-lista (applyDeigFilter). F9: meta-
    # linja viser nå kjøletid + hydrering, så en ferdig deigs vurdering er knyttet
    # til konkrete tall.
    r59 = page.evaluate("""() => {
      const _f=window._deigFilter;
      try{
        const list=[
          {name:'Fredagspizza', config:{method:'poolish',cold:48,hydro:65,type:'napoletana'}, rating:5, finishedAt:'2026-07-20T18:00:00Z', anchorISO:'2026-07-20T18:00:00Z', status:'finished'},
          {name:'Biga-test', config:{method:'biga',cold:24,hydro:70,type:'newyork'}, rating:3, finishedAt:'2026-07-10T18:00:00Z', anchorISO:'2026-07-10T18:00:00Z', status:'finished'},
          {name:'Hurtig hverdag', config:{method:'hurtig',hydro:62,type:'napoletana'}, rating:2, finishedAt:'2026-07-25T18:00:00Z', anchorISO:'2026-07-25T18:00:00Z', status:'finished'}
        ];
        window._deigFilter={q:'biga',method:'',sort:'newest'};
        const search=applyDeigFilter(list).map(b=>b.name);
        window._deigFilter={q:'',method:'poolish',sort:'newest'};
        const methodF=applyDeigFilter(list).map(b=>b.config.method);
        window._deigFilter={q:'',method:'',sort:'newest'};
        const newest=applyDeigFilter(list).map(b=>b.name);
        window._deigFilter={q:'',method:'',sort:'rating'};
        const byRating=applyDeigFilter(list).map(b=>b.rating);
        const _lang=window._lang;
        window._lang='no'; const metaNo=bakeMetaLine(list[0]);
        window._lang='en'; const metaEn=bakeMetaLine(list[0]);
        window._lang=_lang;
        // v0.671: kjøletid-enheten må følge språk — «48t kjøl» (no) / «48h fridge» (en)
        return {search, methodF, newestFirst:newest[0], byRating,
                metaHasCold:metaNo.includes('48t'), metaHasHyd:metaNo.includes('65%'),
                enColdUnit:metaEn.includes('48h fridge') && !metaEn.includes('48t')};
      } finally { window._deigFilter=_f; }
    }""")
    ok59 = (r59.get('search')==['Biga-test'] and r59.get('methodF')==['poolish']
            and r59.get('newestFirst')=='Hurtig hverdag' and r59.get('byRating')==[5,3,2]
            and r59.get('metaHasCold') and r59.get('metaHasHyd') and r59.get('enColdUnit'))
    results.append(('doughs_search_filter_sort_and_config_in_meta', ok59, r59))

    # F7 (v0.667): tilgjengelighet. Avhaking (steg/ingrediens/understeg) er nå ekte
    # role=checkbox med aria-checked + tastaturstøtte (Enter/Space), og den live-
    # oppdaterende statuslinja har aria-live så skjermlesere hører endringene.
    r60 = page.evaluate("""() => {
      const orig={chosen:window._planChosen,type:S.type,method:S.method,openSub:window._openSub};
      try{
        const ing=recipeRowsHTML([{k:'Mel',v:'500g'}], true);
        const sb=deigStatusBarHTML([{title:'x',at:new Date(),passive:false}], false, false);
        window._planChosen=true; S.type='napoletana'; S.method='standard';
        try{ mobGen(); }catch(e){}
        // v0.688: understeg vises per steg — åpne alle så a11y-attributtene rendres.
        const n=document.querySelectorAll('#mob-plan-content .mob-step').length;
        window._openSub=new Set([...Array(n).keys()]);
        try{ mobGen(); }catch(e){}
        const plan=document.getElementById('mob-plan-content').innerHTML;
        return {
          ingA11y: ing.includes('role=\"checkbox\"') && ing.includes('aria-checked') && ing.includes('onkeydown'),
          sbLive: sb.includes('aria-live=\"polite\"'),
          stepA11y: plan.includes('role=\"checkbox\"') && plan.includes('onkeydown=\"if(event.key'),
          substepA11y: plan.includes('substep-item') && /substep-item[^>]*role=\"checkbox\"/.test(plan)
        };
      } finally { window._planChosen=orig.chosen;S.type=orig.type;S.method=orig.method;window._openSub=orig.openSub||new Set(); }
    }""")
    ok60 = all(r60.get(k) for k in ['ingA11y','sbLive','stepA11y','substepA11y'])
    results.append(('checkboxes_keyboard_accessible_and_statusbar_aria_live', ok60, r60))

    # T-i18n (v0.668): PC-visningens statiske HTML oversettes nå — metodekort,
    # seksjonsetiketter, meny, planleggings-boks (via syncStaticI18nUI) og topnav-
    # fanene (L() i gen()). setLang re-rendrer PC-planen når PC er aktiv.
    r61 = page.evaluate("""() => {
      const _lang=window._lang;
      try{
        setLang('en');
        const g=id=>{const e=document.getElementById(id);return e?e.textContent.trim():'';};
        const method=[...document.querySelectorAll('#gmet .mc .mc-t')].map(e=>e.textContent);
        const typeLbl=((document.getElementById('gtype')||{}).previousElementSibling||{}).textContent||'';
        const en={plan:g('pc-lbl-planlegging'), menu:g('pc-menu-manual'), logout:g('pc-menu-logout'), bs:g('pc-bs-lbl'), method0:method[0], typeLbl};
        setLang('no'); const noPlan=g('pc-lbl-planlegging');
        return {en, noPlan, topnavWired:gen.toString().includes(\"L('Steg for steg','Step by step')\"), setLangRendersPc:setLang.toString().includes('gen()')};
      } finally { window._lang=_lang; try{setLang(_lang||'no');}catch(e){} }
    }""")
    e61=r61.get('en',{})
    ok61 = (e61.get('plan')=='📅 Planning' and e61.get('menu')=='📖 User guide' and e61.get('logout')=='Log out'
            and e61.get('bs')=='When do you start?' and e61.get('method0')=='Long-ferment dough'
            and e61.get('typeLbl')=='Pizza type' and r61.get('noPlan')=='📅 Planlegging'
            and r61.get('topnavWired') and r61.get('setLangRendersPc'))
    results.append(('pc_static_html_localized_including_topnav', ok61, r61))

    # v0.669: harmonisert wizard-typografi. Mobil-metodekortene manglet i «chrome
    # beholder størrelse»-zoom-lista, så de ble ~15% større enn resten (derfor så
    # meltype mindre ut). Nå er de zoom-kansellert (zoom<1), og metodekort-tittel
    # (14px) + undertekst (12px) matcher meltype-nedtrekket (14px).
    r62 = page.evaluate("""() => {
      const orig=window._planChosen;
      try{
        window._planChosen=true; setLayout('mob'); mobShowTab('settings');
        try{ wizGoto(2); }catch(e){}
        const wrap=document.getElementById('mob-gmet');
        const wrapZoom = wrap ? parseFloat(getComputedStyle(wrap).zoom) : 1;
        const src=mobMethodCards.toString();
        return {
          methodCardsZoomCancelled: wrapZoom < 0.95,
          titleAt14: src.includes('font-size:14px'),
          subAt12: src.includes('font-size:12px'),
          meltypeRuleWired: [...document.styleSheets].some(ss=>{ try{ return [...ss.cssRules].some(r=>/dropdown-select select/.test(r.selectorText||'') && /14px/.test(r.style&&r.style.fontSize||r.cssText||'')); }catch(e){ return false; } })
        };
      } finally { window._planChosen=orig; }
    }""")
    ok62 = (r62.get('methodCardsZoomCancelled') and r62.get('titleAt14') and r62.get('subAt12'))
    results.append(('wizard_typography_harmonized_method_cards_zoom_cancelled', ok62, r62))

    # v0.670: statuslinja viser nå valgt meltype (mel) sammen med oppstart og
    # steketid, så du med ett blikk ser hvilket mel planen forutsetter.
    r63 = page.evaluate("""() => {
      const _lang=window._lang, _mt=S.meltype;
      try{
        S.meltype='doppio_zero';
        const mk=()=>deigStatusBarHTML([{title:'x',at:new Date(2026,7,3,18,0,0),passive:false}], false, false);
        window._lang='no'; const no=mk();
        window._lang='en'; const en=mk();
        return { noHasFlour: no.includes('🌾 Mel:') && no.includes('Caputo Doppio Zero'),
                 enHasFlour: en.includes('🌾 Flour:') && en.includes('Caputo Doppio Zero') };
      } finally { window._lang=_lang; S.meltype=_mt; }
    }""")
    ok63 = (r63.get('noHasFlour') and r63.get('enHasFlour'))
    results.append(('status_bar_shows_selected_flour_type', ok63, r63))

    # v0.673: «lag pizza nå» satte tiden bakover. Å velge en lang metode mens
    # «Jeg begynner nå» var på, tvang appen over i steketid-modus med en standard-
    # steketid som kunne ligge i fortiden. Nå (1) respekteres start-modus (planen
    # legges framover fra nå, ingen fortids-oppstart), og (2) i steketid-modus
    # flytter ensureFeasibleBakeTime() standardtiden framover til oppstarten er mulig.
    r64 = page.evaluate("""() => {
      const orig={mode:S.mode,method:S.method,cold:S.cold,type:S.type,temp:S.temp,mt:S.meltype,lang:window._lang,chosen:window._planChosen};
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob'); mobShowTab('settings');
        const p2=n=>String(n).padStart(2,'0');

        // (1) Lang metode i «Jeg begynner nå» skal IKKE tvinges til steketid-modus.
        S.type='napoletana'; S.cold=48; S.temp=22; S.meltype='doppio_zero';
        mobSetMode('start');
        const card=Array.from(document.querySelectorAll('#mob-gmet > div')).find(c=>c.dataset.v==='standard');
        if(card) card.click();
        const stayedStart = (S.mode==='start' && S.method==='standard');

        // Framoverplan fra nå: første aktive steg ligger ikke i fortiden.
        const steps=computeCurrentSteps();
        const first=steps.find(s=>!s.passive)||steps[0];
        let fat=first?first.at:null; if(fat && !(fat instanceof Date)) fat=new Date(fat);
        const startNotInPast = !!fat && fat.getTime() >= Date.now()-2*60000;

        // (2) ensureFeasibleBakeTime flytter en for-tidlig standard-steketid framover.
        mobSetMode('end');
        const soon=new Date(Date.now()+2*3600000); // 2t fram — håpløst for en ~52t metode
        document.getElementById('mob-ed').value = soon.getFullYear()+'-'+p2(soon.getMonth()+1)+'-'+p2(soon.getDate());
        document.getElementById('mob-et').value = p2(soon.getHours())+':'+p2(soon.getMinutes());
        ensureFeasibleBakeTime();
        const eb=earliestBakeAt();
        const dv=document.getElementById('mob-ed').value, tv=document.getElementById('mob-et').value;
        const feasibleAfterFix = !!eb && new Date(dv+'T'+tv).getTime() >= eb.getTime();

        return {
          stayedStart, startNotInPast, feasibleAfterFix,
          noForceInMethodPick: !mobMethodCards.toString().includes(\"mobSetMode('end')\"),
          modeSwitchEnsuresFeasible: mobSetMode.toString().includes('ensureFeasibleBakeTime'),
          // Steg 3 skal verken tvinge steketid-modus eller auto-fikse tiden —
          // en bevisst for-tidlig steketid skal fortsatt flagges der.
          wizCheckNoForceNoAutofix: !wizCheckRefresh.toString().includes(\"mobSetMode('end')\") && !wizCheckRefresh.toString().includes('ensureFeasibleBakeTime')
        };
      } finally { S.mode=orig.mode;S.method=orig.method;S.cold=orig.cold;S.type=orig.type;S.temp=orig.temp;S.meltype=orig.mt;window._lang=orig.lang;window._planChosen=orig.chosen; }
    }""")
    ok64 = all(r64.get(k) for k in ['stayedStart','startNotInPast','feasibleAfterFix','noForceInMethodPick','modeSwitchEnsuresFeasible','wizCheckNoForceNoAutofix'])
    results.append(('make_now_respects_start_mode_and_feasible_bake_time', ok64, r64))

    # v0.674: «Jeg begynner nå» er en kom-i-gang-modus uten frist. Kvalitetssjekken
    # viser da en rolig kvittering («✓ Du setter i gang nå») med kvalitets-/livsstils-
    # hint som myke «Verdt å vite»-notater — ikke den røde «N ting å se på»-telleren.
    # I «Planlagt steketid» (med frist) er sjekken uendret: samme underliggende
    # varsel rammes fortsatt inn som noe å se på.
    r65 = page.evaluate("""() => {
      const orig={mode:S.mode,method:S.method,cold:S.cold,type:S.type,mt:S.meltype,lang:window._lang,chosen:window._planChosen};
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob'); mobShowTab('settings');
        // Svakt mel + veldig lang kald gjæring -> kvalitets-hint (uten mode-vakt),
        // slår til i begge modi, så vi kan sammenligne innrammingen A/B.
        S.type='napoletana'; S.method='standard'; S.cold=100; S.meltype='doppio_zero';
        const el=document.getElementById('wiz-check');

        S.mode='start'; wizCheckRender();
        const startHtml=el.innerHTML;

        S.mode='end';
        const p2=n=>String(n).padStart(2,'0');
        const soon=new Date(Date.now()+2*3600000);
        document.getElementById('mob-ed').value=soon.getFullYear()+'-'+p2(soon.getMonth()+1)+'-'+p2(soon.getDate());
        document.getElementById('mob-et').value=p2(soon.getHours())+':'+p2(soon.getMinutes());
        wizCheckRender();
        const endHtml=el.innerHTML;

        return {
          startReceipt: startHtml.includes('Du setter i gang nå'),
          startSoftHint: startHtml.includes('Verdt å vite'),
          startNoAlarm: !startHtml.includes('ting å se på'),
          endStillAlarms: endHtml.includes('ting å se på') || endHtml.includes('Oppstarten har allerede passert')
        };
      } finally { S.mode=orig.mode;S.method=orig.method;S.cold=orig.cold;S.type=orig.type;S.meltype=orig.mt;window._lang=orig.lang;window._planChosen=orig.chosen; try{wizCheckRender();}catch(e){} }
    }""")
    ok65 = all(r65.get(k) for k in ['startReceipt','startSoftHint','startNoAlarm','endStillAlarms'])
    results.append(('make_now_shows_calm_receipt_not_alarm_counter', ok65, r65))

    # v0.675: statuslinje-tittelen ble kuttet midt i ordet («… pizza · Lon…»).
    # Nå brukes det korte typenavnet (tnShort, uten «pizza»-halet) og tittelen
    # brytes i stedet for å avkortes med ellipse.
    r66 = page.evaluate("""() => {
      const _lang=window._lang, _m=S.method, _t=S.type;
      try{
        S.type='napoletana'; S.method='standard';
        const mk=()=>deigStatusBarHTML([{title:'x',at:new Date(2026,7,3,18,0,0),passive:false}], false, false);
        window._lang='en'; const en=mk();
        window._lang='no'; const no=mk();
        // Første tittel-div (font-weight:700 rett etter space-between-raden).
        const titleStyle = en.split('font-weight:700')[1].split('>')[0];
        return {
          // v0.833: navnedelen leses fra registeret; testens poeng er formatet
          // («Type · Metode», uten «pizza»-suffiks og uten ellipse).
          enShort: en.includes('Neapolitan · '+(window._lang='en', mN('standard'))),
          enNoPizzaSuffix: !en.includes('Neapolitan pizza ·'),
          noShort: no.includes('Napoletansk · '+(window._lang='no', mN('standard'))),
          noEllipsisTruncation: !titleStyle.includes('text-overflow:ellipsis') && !titleStyle.includes('white-space:nowrap')
        };
      } finally { window._lang=_lang; S.method=_m; S.type=_t; }
    }""")
    ok66 = all(r66.get(k) for k in ['enShort','enNoPizzaSuffix','noShort','noEllipsisTruncation'])
    results.append(('status_bar_title_short_type_and_wraps_not_truncates', ok66, r66))

    # v0.676: langtidsdeig får merkede kald-tid-valg rett under metodevalget (som
    # hurtig/kveld), i tillegg til slideren i Finjuster. Chip og slider setter
    # samme S.cold (ett sannhetsgrunnlag), og radene skjules for hurtigdeig.
    r67 = page.evaluate("""() => {
      const orig={mode:S.mode,method:S.method,cold:S.cold,type:S.type,lang:window._lang,chosen:window._planChosen};
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob'); mobShowTab('settings');
        try{ wizGoto(2); }catch(e){}
        S.type='napoletana';
        // v0.833: velg paa metodeNOEKKEL — testen handler om kald-tid-chipsene,
        // ikke om hva metodene heter.
        const pick=v=>{const c=[...document.querySelectorAll('#mob-gmet > div')].find(x=>x.dataset.v===v); if(c) c.click(); return !!c;};
        pick('standard');
        const rows=[...document.querySelectorAll('#mob-srows > div')].map(d=>d.textContent.trim());
        const ssubShown = document.getElementById('mob-ssub').style.display!=='none';
        // Klikk «72 timer» -> S.cold=72
        const r72=[...document.querySelectorAll('#mob-srows > div')].find(d=>d.textContent.includes('72'));
        if(r72) r72.click();
        const coldAfterChip=S.cold;
        // Slider (mobUCold) -> chip re-highlightes = ett sannhetsgrunnlag
        mobUCold(48);
        const chip48=[...document.querySelectorAll('#mob-srows > div')].find(d=>d.textContent.includes('48'));
        const chip48On = !!(chip48 && chip48.getAttribute('style').includes('600'));
        // Skjules for hurtigdeig
        pick('hurtig');
        const hiddenForHurtig = document.getElementById('mob-ssub').style.display==='none';
        // Engelske etiketter (kall byggeren direkte med en=språk)
        window._lang='en'; mobBuildSrows();
        const enRows=[...document.querySelectorAll('#mob-srows > div')].map(d=>d.textContent.trim());
        return {
          hasThreeLabelled: rows.length===3 && rows[0].includes('24 timer') && rows[0].includes('Rett fram') && rows[2].includes('72 timer') && rows[2].includes('Full smak'),
          ssubShown, coldAfterChip, chip48On, hiddenForHurtig,
          enLabelled: enRows.length===3 && enRows[0].includes('24 hours') && enRows[0].includes('Straightforward') && enRows[2].includes('Full flavor')
        };
      } finally { S.mode=orig.mode;S.method=orig.method;S.cold=orig.cold;S.type=orig.type;window._lang=orig.lang;window._planChosen=orig.chosen; }
    }""")
    ok67 = (r67.get('hasThreeLabelled') and r67.get('ssubShown') and r67.get('coldAfterChip')==72
            and r67.get('chip48On') and r67.get('hiddenForHurtig') and r67.get('enLabelled'))
    results.append(('longferment_gets_labelled_cold_time_picks_like_quick_dough', ok67, r67))

    # v0.677: (1) «Verdt å vite»-hintene i nå-modus kan ignoreres (ikke tvunget
    # _warnShowAll), mens steketid-modus beholder full sjekkliste uten ignorer.
    # (2) «Annet mel / ikke i listen» (generic) demper det mel-spesifikke varselet,
    # vises språk-bevisst i statuslinja, og skjevfordeler ikke kald-tak/Smart-plan.
    r68 = page.evaluate("""() => {
      const orig={mode:S.mode,method:S.method,cold:S.cold,type:S.type,hydro:S.hydro,mt:S.meltype,lang:window._lang,chosen:window._planChosen};
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob'); mobShowTab('settings');
        S.type='napoletana'; S.method='standard'; S.cold=100; S.hydro=65;
        const el=document.getElementById('wiz-check');
        // (1) Ignorer-knapp i nå-modus, ikke i steketid-modus
        S.meltype='nuvola';
        S.mode='start'; wizCheckRender(); const startHasIgnore = el.innerHTML.includes('Ignorer');
        const p2=n=>String(n).padStart(2,'0'); const soon=new Date(Date.now()+2*3600000);
        document.getElementById('mob-ed').value=soon.getFullYear()+'-'+p2(soon.getMonth()+1)+'-'+p2(soon.getDate());
        document.getElementById('mob-et').value='18:00';
        S.mode='end'; wizCheckRender(); const endHasIgnore = el.innerHTML.includes('Ignorer');
        // (1b) Faktisk ignorering i nå-modus skjuler nettopp mel-hintet (flere
        // varsler fyrer ved 100t, så vi treffer mel-varselets EGEN ignorer-knapp).
        S.mode='start'; wizCheckRender();
        const meltypeWrap=[...el.querySelectorAll('.warn-dismiss-wrap')].find(w=>w.textContent.includes('gjæret lenger enn anbefalt'));
        let dismissedHides=false;
        if(meltypeWrap){ meltypeWrap.querySelector('.warn-dismiss-btn').click(); dismissedHides = !document.getElementById('wiz-check').innerHTML.includes('gjæret lenger enn anbefalt'); }
        _dismissedWarnings.clear();
        // (2) «Annet mel»: varsel dempet
        S.meltype='nuvola'; const nuvolaWarns = meltypeWarningHTML().length>0;
        S.meltype='annet'; const annetSuppressed = meltypeWarningHTML()==='';
        // (2b) statuslinje språk-bevisst
        const sb=()=>deigStatusBarHTML([{title:'x',at:new Date(),passive:false}],false,false);
        window._lang='no'; const sbNo=sb().includes('Annet mel');
        window._lang='en'; const sbEn=sb().includes('Other flour'); window._lang='no';
        // (2c) aggregater upåvirket
        const coldCap = Math.max(...MELTYPER.map(m=>m.ferm.mx));
        const annetInSmart = MELTYPER.filter(m=>30>=m.ferm.mn && 30<=m.ferm.mx).some(m=>m.v==='annet');
        return { startHasIgnore, endHasIgnore, dismissedHides, nuvolaWarns, annetSuppressed, sbNo, sbEn, coldCap, annetInSmart };
      } finally { S.mode=orig.mode;S.method=orig.method;S.cold=orig.cold;S.type=orig.type;S.hydro=orig.hydro;S.meltype=orig.mt;window._lang=orig.lang;window._planChosen=orig.chosen; try{_dismissedWarnings.clear();}catch(e){} }
    }""")
    ok68 = (r68.get('startHasIgnore') and not r68.get('endHasIgnore') and r68.get('dismissedHides')
            and r68.get('nuvolaWarns') and r68.get('annetSuppressed') and r68.get('sbNo') and r68.get('sbEn')
            and r68.get('coldCap')==120 and not r68.get('annetInSmart'))
    results.append(('warnings_dismissible_in_now_mode_and_generic_flour_suppresses_meltype', ok68, r68))

    # v0.678: overmodnings-varselet (flour-agnostisk fysikk) fyrer fortsatt for
    # «Annet mel», men med en softere, usikkerhets-erkjennende ramme i stedet for
    # «⚠️ fare for overfermentering» — sansesjekken beholdes. Kjente mel uendret.
    r69 = page.evaluate("""() => {
      const orig={type:S.type,method:S.method,cold:S.cold,bigaH:S.bigaH,mt:S.meltype,lang:window._lang};
      try{
        window._lang='no'; S.type='napoletana'; S.method='biga'; S.cold=78; S.bigaH=24; // stables til >92t
        S.meltype='manitoba'; const known=overfermentWarningHTML();
        S.meltype='annet'; const gen=overfermentWarningHTML();
        window._lang='en'; const genEn=overfermentWarningHTML();
        return {
          knownFiresAlarm: known.includes('fare for overfermentering'),
          genSoftTitle: gen.includes('Lang gjæring for et ukjent mel') && !gen.includes('fare for overfermentering'),
          genKeepsCheck: gen.includes('sjekk deigen mot slutten') && gen.includes('et veldig sterkt mel kan tåle det'),
          genEnSoft: genEn.includes('Long fermentation for an unknown flour') && genEn.includes('a very strong flour may handle it')
        };
      } finally { S.type=orig.type;S.method=orig.method;S.cold=orig.cold;S.bigaH=orig.bigaH;S.meltype=orig.mt;window._lang=orig.lang; }
    }""")
    ok69 = all(r69.get(k) for k in ['knownFiresAlarm','genSoftTitle','genKeepsCheck','genEnSoft'])
    results.append(('overferment_softened_for_generic_flour_alarm_for_known', ok69, r69))

    # v0.679: «Mer → Visning»-seksjonen var zoom-kansellert (.fs-visning-wrap holdt
    # den på «chrome»-størrelse) så teksten ble mindre enn resten av skjermen. Nå
    # skalerer den med lesetekst som nabo-seksjonen (Språk/Enheter): felt-etikettene
    # matcher, og ingenting flyter over horisontalt på noe skriftnivå.
    r70 = page.evaluate("""() => {
      const orig=window._planChosen;
      try{
        window._planChosen=true; setLayout('mob'); mobShowTab('tips');
        const eff = (id,sel) => { let el=document.getElementById(id); if(sel) el=el&&el.querySelector(sel); if(!el) return null;
          let z=1,n=el; while(n&&n!==document.documentElement){z*=(parseFloat(getComputedStyle(n).zoom)||1);n=n.parentElement;}
          return Math.round(parseFloat(getComputedStyle(el).fontSize)*z*10)/10; };
        const themeL=eff('mob-theme-lbl'), fsL=eff('mob-fs-lbl'), langL=eff('mob-i18n-lang-lbl');
        const fsBtn=eff('mob-fs-seg','.o'), langBtn=eff('mob-l-no');
        const ov={}; for(const lvl of ['','fs-large','fs-xlarge','fs-xxlarge']){
          document.body.classList.remove('fs-large','fs-xlarge','fs-xxlarge'); if(lvl)document.body.classList.add(lvl);
          ov[lvl||'normal']=document.documentElement.scrollWidth-document.documentElement.clientWidth;
        } document.body.classList.remove('fs-large','fs-xlarge','fs-xxlarge');
        const notCancelled = ![...document.styleSheets].some(ss=>{ try{ return [...ss.cssRules].some(r=>/fs-visning-wrap/.test(r.selectorText||'')); }catch(e){ return false; } });
        return {
          labelsMatchNeighbor: themeL!=null && themeL===fsL && fsL===langL,
          buttonsMatchNeighbor: fsBtn!=null && fsBtn===langBtn,
          noOverflowAnyLevel: Object.values(ov).every(v=>v<=0),
          visningNotZoomCancelled: notCancelled
        };
      } finally { window._planChosen=orig; }
    }""")
    ok70 = all(r70.get(k) for k in ['labelsMatchNeighbor','buttonsMatchNeighbor','noOverflowAnyLevel','visningNotZoomCancelled'])
    results.append(('display_section_scales_like_page_not_zoom_cancelled', ok70, r70))

    # v0.681: Smart-plan-metode-filter. Seks avhukinger i beta-panelet styrer hvilke
    # metoder som foreslås (kun forslag — manuell velger uberørt). Ekskluderte
    # metoder faller ut av søket; persisteres i localStorage; skrur du av ALT
    # slappes filteret (relaxed-flagg) så skjermen aldri blir tom.
    r71 = page.evaluate("""() => {
      const _lang=window._lang, _saved=localStorage.getItem('pizzaBetaMethods');
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob'); mobShowTab('beta');
        _betaMethods=null; try{localStorage.removeItem('pizzaBetaMethods');}catch(e){}
        renderBetaMethodFilter();
        const rows=document.querySelectorAll('#mob-beta-methods-rows > div').length;
        const d=new Date(Date.now()+140*3600000); d.setHours(18,0,0,0); // langt anker: alle metoder gjennomførbare
        const methodsIn=()=>[...new Set(searchAllMethods(new Date(d)).map(c=>c.snapshot.method))];
        const before=methodsIn();
        // skru av biga/poolish/mania
        ['biga','poolish','mania'].forEach(m=>toggleBetaMethod(m));
        const after=methodsIn();
        const persisted=JSON.parse(localStorage.getItem('pizzaBetaMethods')||'{}');
        const header=document.getElementById('mob-beta-methods-lbl').textContent;
        // skru av resten -> relaxed fallback, ikke tomt
        ['standard','hurtig','kveld'].forEach(m=>toggleBetaMethod(m));
        const resAll=searchAllMethods(new Date(d));
        const relaxed=window._betaFilterRelaxed, nonEmpty=resAll.length>0;
        return {
          rows, allSix: ['standard','poolish','biga','mania','hurtig','kveld'].every(m=>before.includes(m)),
          excludedGone: !after.includes('biga') && !after.includes('poolish') && !after.includes('mania') && after.includes('standard'),
          persistedOff: persisted.biga===false && persisted.poolish===false && persisted.standard===true,
          headerCount: header.includes('3 av 6'),
          relaxedWhenAllOff: relaxed===true && nonEmpty,
          manualUntouched: typeof mobMethodCards==='function' && !mobMethodCards.toString().includes('betaMethodAllowed')
        };
      } finally {
        window._lang=_lang; _betaMethods=null;
        if(_saved===null){ try{localStorage.removeItem('pizzaBetaMethods');}catch(e){} } else { try{localStorage.setItem('pizzaBetaMethods',_saved);}catch(e){} }
      }
    }""")
    ok71 = all(r71.get(k) for k in ['rows','allSix','excludedGone','persistedOff','headerCount','relaxedWhenAllOff','manualUntouched']) and r71.get('rows')==6
    results.append(('smartplan_method_filter_excludes_suggestions_persists_relaxes_when_empty', ok71, r71))

    # v0.682: etter at kald-taket ble hevet til 120t (v0.680) løftet «lengst =
    # best smak»-tiebreaken stadig ~115t-deiger som BARE Manitoba støtter. Nå veies
    # mel-støtte inn (kappet ved 3): topp-forslaget foretrekker en gjæringstid
    # flere mel takler (~48t, 5 mel) framfor 115t (1 mel) — men den lange finnes
    # fortsatt i puljen (under «Se flere alternativer»).
    r72 = page.evaluate("""() => {
      const _sched=window._pizzatidSchedule;
      try{
        window._planChosen=true; setLayout('mob');
        const allDay=[['00:00','23:59'],null];
        window._pizzatidSchedule={mon:allDay,tue:allDay,wed:allDay,thu:allDay,fri:allDay,sat:allDay,sun:allDay}; // null konflikter
        const d=new Date(Date.now()+150*3600000); d.setHours(18,0,0,0); // masse tid -> alle lengder gjennomførbare
        const res=searchAllMethods(new Date(d));
        const top=res[0];
        const topSupport=flourMatchesForHours(top.totalHrs).length;
        return {
          topSupportedByMany: topSupport>=3,
          topNotExtreme: Math.round(top.totalHrs)<=60,
          longStillInPool: res.some(c=>Math.round(c.totalHrs)>=110),
          supportFieldWired: searchAllMethods.toString().includes('_support')
        };
      } finally { window._pizzatidSchedule=_sched; }
    }""")
    ok72 = all(r72.get(k) for k in ['topSupportedByMany','topNotExtreme','longStillInPool','supportFieldWired'])
    results.append(('smartplan_prefers_broadly_supported_ferment_over_extreme_length', ok72, r72))


def _atferd_4a(page, results):

    # v0.683: tidskonflikt-merket på et steg som havner utenfor din LEDIGE tid sa
    # feilaktig «utenfor spisetid» (du spiser ikke da — du jobber), og var norsk-
    # only. Nå: «utenfor ledig tid» / «outside free time», tospråklig.
    r73 = page.evaluate("""() => {
      const _sched=window._pizzatidSchedule, _lang=window._lang, _m=S.method, _hh=S.hurtigH, _mode=S.mode;
      try{
        window._planChosen=true; setLayout('mob');
        window._pizzatidSchedule={mon:[null,null],tue:[null,null],wed:[null,null],thu:[null,null],fri:[null,null],sat:[null,null],sun:[null,null]};
        S.type='napoletana'; S.method='hurtig'; S.hurtigH=4; S.mode='end';
        const d=new Date(Date.now()+30*3600000); d.setHours(14,0,0,0); // oppstart ~kl 10, dagtid
        document.getElementById('mob-ed').value=d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
        document.getElementById('mob-et').value='14:00';
        mobShowTab('plan');
        const grab=()=>{const f=document.querySelector('#mob-plan-content .conflict-flag'); return f?f.textContent.trim():'';};
        window._lang='no'; mobGen(); const no=grab();
        window._lang='en'; mobGen(); const en=grab();
        return {
          noCorrect: no.includes('utenfor ledig tid') && !no.includes('spisetid'),
          enTranslated: en.includes('outside free time'),
          srcNoSpisetid: !renderSteps.toString().includes('utenfor spisetid')
        };
      } finally { window._pizzatidSchedule=_sched; window._lang=_lang; S.method=_m; S.hurtigH=_hh; S.mode=_mode; }
    }""")
    ok73 = all(r73.get(k) for k in ['noCorrect','enTranslated','srcNoSpisetid'])
    results.append(('conflict_flag_says_free_time_not_eating_time_bilingual', ok73, r73))

    # v0.684: meltypene ligger nå på server (/api/flours) med innebygd seed-fallback.
    # Nedtrekkene genereres fra MELTYPER (så server-mel dukker opp), «annet» er en
    # frontend-sentinel som alltid ligger sist, og applyFlours overstyrer trygt
    # (validerer, beholder seed ved ugyldig/tom respons).
    r74 = page.evaluate("""() => {
      const _lang=window._lang, _mt=S.meltype;
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob'); mobShowTab('settings');
        const opts=id=>[...document.getElementById(id).options].map(o=>o.value);
        const seedOpts=opts('mob-gmel');
        const seedLen=MELTYPER.length;
        // annet språk-bevisst
        window._lang='en'; populateMeltypeSelects();
        const annetEn=[...document.getElementById('mob-gmel').options].find(o=>o.value==='annet').textContent;
        window._lang='no'; populateMeltypeSelects();
        // applyFlours: server-data bytter ut, annet beholdes sist
        applyFlours([{v:'nytt_mel',t:'Test Supermel',protein:'15%',w:'400',hydro:'65–90%',hydroRange:{mn:65,mx:90},ferm:{mn:24,mx:96}}]);
        populateMeltypeSelects();
        const afterOpts=opts('mob-gmel');
        const newPresent=MELTYPER.some(f=>f.v==='nytt_mel');
        const annetLastAfter=MELTYPER[MELTYPER.length-1].v==='annet';
        // ugyldig/tom -> behold forrige
        const before=MELTYPER.length; applyFlours([]); const emptyKept=MELTYPER.length===before;
        applyFlours('garbage'); const junkKept=MELTYPER.length===before;
        // gjenopprett seed for etterfølgende tester
        applyFlours(MELTYPER_SEED); populateMeltypeSelects();
        return {
          dropdownGenerated: seedOpts.length===seedLen && seedOpts[0]==='dallari',
          annetLastSeed: seedOpts.slice(-1)[0]==='annet',
          annetSentinelNotInSeedConst: !MELTYPER_SEED.some(f=>f.v==='annet'),
          annetEnTranslated: annetEn.includes('Other'),
          serverFlourAppears: newPresent && afterOpts.includes('nytt_mel'),
          annetLastAfterApply: annetLastAfter,
          invalidKeepsPrev: emptyKept && junkKept,
          loadsFloursAtStartup: loadConfigThenStart.toString().includes('/api/flours')
        };
      } finally { window._lang=_lang; S.meltype=_mt; try{applyFlours(MELTYPER_SEED);populateMeltypeSelects();}catch(e){} }
    }""")
    ok74 = all(r74.get(k) for k in ['dropdownGenerated','annetLastSeed','annetSentinelNotInSeedConst','annetEnTranslated','serverFlourAppears','annetLastAfterApply','invalidKeepsPrev','loadsFloursAtStartup'])
    results.append(('flour_types_server_backed_with_seed_fallback_and_generated_dropdowns', ok74, r74))

    # v0.685 (fase 2): admin-editor for meltyper + dynamisk kald-tak. COLD_MAX
    # utledes nå fra sterkeste mels ferm.mx (legger admin inn et sterkere mel,
    # strekker slideren seg). Editoren lister ekte mel (ikke «annet»), og lagring
    # POST-er riktig payload til /api/flours/admin.
    r75 = page.evaluate("""() => {
      const _mt=S.meltype, _pw=window._adminPassword;
      try{
        window._planChosen=true; setLayout('mob'); mobShowTab('settings'); syncMobControls();
        const out={};
        // dynamisk COLD_MAX
        out.coldMaxSeed=COLD_MAX;
        applyFlours([{v:'super',t:'Supermel',protein:'15%',w:'450',hydro:'70–95%',hydroRange:{mn:70,mx:95},ferm:{mn:24,mx:150}}]);
        syncMobControls();
        out.coldMaxGrows = COLD_MAX===150 && document.getElementById('mob-csl').getAttribute('max')==='150';
        applyFlours(MELTYPER_SEED); syncMobControls();
        out.coldMaxRestored = COLD_MAX===120;
        out.derivesFromData = recomputeColdMax.toString().includes('ferm.mx');
        // editor
        window._adminPassword='x'; openFlourEditor();
        out.editorOpens = document.getElementById('flour-modal').style.display==='flex';
        out.listsRealFlours = document.querySelectorAll('#flour-modal-body .admin-card').length===10;
        out.annetExcluded = ![...document.querySelectorAll('#flour-modal-body .admin-uname')].some(e=>e.textContent.includes('Annet'));
        out.hasForm = !!document.getElementById('flour-f-t') && !!document.getElementById('flour-f-fmx');
        // save payload via mock fetch
        let cap=null; const _f=window.fetch;
        window.fetch=(url,opts)=>{ cap={url,opts}; return Promise.resolve({status:200,ok:true,json:()=>Promise.resolve({ok:true,flours:MELTYPER_SEED})}); };
        renderFlourEditor();
        document.getElementById('flour-f-t').value='Ny Testmel';
        document.getElementById('flour-f-hmn').value='60'; document.getElementById('flour-f-hmx').value='80';
        document.getElementById('flour-f-fmn').value='12'; document.getElementById('flour-f-fmx').value='60';
        return new Promise(resolve=>{ saveFlour().then(()=>{
          window.fetch=_f; closeFlourModal();
          const body=cap?JSON.parse(cap.opts.body):{};
          out.savePatch = cap && cap.url==='/api/flours/admin' && cap.opts.method==='PATCH';
          out.savePayloadOk = !!(body.flour && body.flour.v==='ny_testmel' && body.flour.ferm.mx===60 && body.password==='x');
          resolve(out);
        }); });
      } finally { S.meltype=_mt; window._adminPassword=_pw; try{applyFlours(MELTYPER_SEED);syncMobControls();}catch(e){} }
    }""")
    ok75 = all(r75.get(k) for k in ['coldMaxGrows','coldMaxRestored','derivesFromData','editorOpens','listsRealFlours','annetExcluded','hasForm','savePatch','savePayloadOk'])
    results.append(('flour_admin_editor_and_dynamic_cold_cap', ok75, r75))

    # v0.689: Kopier/Kalender/Lagre flyttet fra statuslinja (topp) til bunnen av
    # tidsplanen (ikke sticky) — sjeldent brukt, tar ikke lenger toppplass.
    r76 = page.evaluate("""() => {
      window._planChosen=true; setLayout('mob'); S.type='napoletana'; S.method='standard'; S.mode='start';
      mobShowTab('plan'); mobGen();
      const plan=document.getElementById('mob-plan-content');
      const statusBar=plan.querySelector('[aria-live]');
      const bottom=[...plan.querySelectorAll('div')].find(d=>d.textContent.includes('Med denne planen'));
      const savebtn=plan.querySelector('#mob-savebake-btn');
      const steps=[...plan.querySelectorAll('.mob-step')];
      const lastStep=steps[steps.length-1];
      const saveAfterSteps = !!(savebtn && lastStep && (savebtn.compareDocumentPosition(lastStep) & Node.DOCUMENT_POSITION_PRECEDING));
      return {
        topHasNoActions: !!statusBar && !statusBar.textContent.includes('Kopier'),
        hasBottomActions: !!bottom && bottom.textContent.includes('Kopier') && bottom.textContent.includes('Lagre'),
        saveAfterSteps
      };
    }""")
    ok76 = all(r76.get(k) for k in ['topHasNoActions','hasBottomActions','saveAfterSteps'])
    results.append(('plan_export_save_actions_moved_to_bottom', ok76, r76))

    # v0.691 (justert skisse B): kortet viser selve stegteksten (desc) igjen — den
    # er «hva du gjør» og skal alltid være synlig. Detaljene ligger bak rene ikoner
    # på samme linje: 🧾 ingredienser (nå ikon-kun, på lik linje med de andre),
    # 📋 understeg, 💡 tips. Ingen ingrediens-chips før 🧾 trykkes.
    r77 = page.evaluate("""() => {
      window._openIng=new Set(); window._openSub=new Set(); window._openTip=new Set();
      window._planChosen=true; setLayout('mob'); S.type='napoletana'; S.method='standard'; S.mode='start';
      mobShowTab('plan'); mobGen();
      const plan=()=>document.getElementById('mob-plan-content');
      const chipsBefore=plan().querySelectorAll('.mob-needchip').length;
      const descBefore=plan().querySelectorAll('.mob-sdesc').length;
      const btns=[...plan().querySelectorAll('.step-detail-btn')];
      const ingBtn=btns.find(b=>b.textContent.trim()==='🧾');
      const ingIconOnly=!!ingBtn && !ingBtn.textContent.toLowerCase().includes('ingred');
      const howIconOnly=!!btns.find(b=>b.textContent.trim()==='📋');
      const tipIconOnly=!!btns.find(b=>b.textContent.trim()==='💡');
      if(ingBtn) ingBtn.click();
      const chipsAfter=plan().querySelectorAll('.mob-needchip').length;
      window._openIng=new Set(); window._openSub=new Set(); window._openTip=new Set();
      return {
        chipsHiddenByDefault: chipsBefore===0,
        descShownByDefault: descBefore>0,
        ingIconOnly,
        ingRevealsChips: chipsAfter>0,
        howIconOnly, tipIconOnly
      };
    }""")
    ok77 = all(r77.get(k) for k in ['chipsHiddenByDefault','descShownByDefault','ingIconOnly','ingRevealsChips','howIconOnly','tipIconOnly'])
    results.append(('step_card_text_shown_details_behind_icons', ok77, r77))

    # v0.694: tidspunktet i steg-kortet brakk stygt midt i datoen («man 3. aug kl.»
    # / «15:10 · 30 min») fordi .mob-stim/.stim manglet white-space:nowrap. Tiden
    # skal holdes på én linje; skulle den + stedet ikke få plass, wrapper .mob-smeta
    # (flex-wrap) stedet ned i stedet for å splitte datoen. Sjekker computed style
    # på både mobil (.mob-stim) og PC (.stim).
    r78 = page.evaluate("""() => {
      window._openIng=new Set(); window._openSub=new Set(); window._openTip=new Set();
      window._planChosen=true; setLayout('mob'); S.type='napoletana'; S.method='standard'; S.mode='start';
      mobShowTab('plan'); mobGen();
      const mobTime=document.querySelector('#mob-plan-content .mob-stim');
      const mobNowrap = mobTime ? getComputedStyle(mobTime).whiteSpace==='nowrap' : false;
      document.body.classList.remove('mob-mode'); document.body.classList.add('pc-mode');
      gen();
      const pcTime=document.querySelector('#p-plan .stim');
      const pcNowrap = pcTime ? getComputedStyle(pcTime).whiteSpace==='nowrap' : false;
      document.body.classList.remove('pc-mode'); document.body.classList.add('mob-mode');
      return { hadMobTime:!!mobTime, mobNowrap, hadPcTime:!!pcTime, pcNowrap };
    }""")
    ok78 = all(r78.get(k) for k in ['hadMobTime','mobNowrap','hadPcTime','pcNowrap'])
    results.append(('step_time_stays_on_one_line', ok78, r78))

    # v0.695: ikonraden (🧾/📋/💡) hoppet opp/ned når man åpnet understeg, fordi den
    # lå UNDER prosateksten — og v0.693 lar teksten vike for sjekklista. Nå er raden
    # forankret rett under tittelen (over alt utvidbart innhold). Sjekker at
    # .step-detail-icons har SAMME posisjon blant kortets barn før og etter at
    # understeg åpnes (altså ikke flytter seg), og at den ligger foran både desc og
    # understeg-lista.
    r79 = page.evaluate("""() => {
      window._openIng=new Set(); window._openSub=new Set(); window._openTip=new Set();
      window._planChosen=true; setLayout('mob'); S.type='napoletana'; S.method='standard'; S.mode='start';
      mobShowTab('plan'); mobGen();
      const idxOfIcons=()=>{
        const icons=document.querySelector('#mob-plan-content .mob-step .step-detail-icons');
        if(!icons) return -1;
        return Array.prototype.indexOf.call(icons.parentElement.children, icons);
      };
      const idxClosed=idxOfIcons();
      // desc synlig og LIGGER ETTER ikonene når understeg er lukket
      const bodyClosed=document.querySelector('#mob-plan-content .mob-step .mob-sbody, #mob-plan-content .mob-step').innerHTML;
      const iconsBeforeDesc = bodyClosed.indexOf('step-detail-icons') < bodyClosed.indexOf('mob-sdesc');
      // åpne understeg på steg 0
      window._openSub=new Set([0]); mobGen();
      const idxOpen=idxOfIcons();
      const bodyOpen=document.querySelector('#mob-plan-content .mob-step .mob-sbody, #mob-plan-content .mob-step').innerHTML;
      const iconsBeforeSubs = bodyOpen.indexOf('step-detail-icons') < bodyOpen.indexOf('substep-list');
      window._openIng=new Set(); window._openSub=new Set(); window._openTip=new Set();
      return { idxClosed, idxOpen, stable: idxClosed>=0 && idxClosed===idxOpen,
               iconsBeforeDesc, iconsBeforeSubs };
    }""")
    ok79 = all(r79.get(k) for k in ['stable','iconsBeforeDesc','iconsBeforeSubs'])
    results.append(('step_detail_icons_anchored_do_not_jump', ok79, r79))

    # v0.696: ventebanneret etter «Lag poolish» sa «La stå i kjøleskap» når planen
    # hadde en kjøleskapspause (next.loc==='kjol'), selv om poolishen faktisk gjærer
    # ved ROMTEMPERATUR. Poolish/biga-fermentering skal merkes som romtemperatur;
    # kjøleskaps-poolish (S.poolishCold) skal si «modnes kaldt».
    r80 = page.evaluate("""() => {
      const orig={method:S.method,cold:S.poolishCold,pause:S.poolishPauseH,ph:S.poolishH};
      window._openSub=new Set(); window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='poolish'; S.poolishCold=false; S.poolishPauseH=6; S.poolishH=14; S.mode='start';
      mobShowTab('plan'); mobGen();
      const steps=[...document.querySelectorAll('#mob-plan-content .mob-step')];
      const titleOf=st=>{const t=st.querySelector('.mob-stit'); return t?t.textContent:'';};
      const poolishStep=steps.find(st=>/lag poolish/i.test(titleOf(st)));
      const hasPause=steps.some(st=>/kjøleskapspause/i.test(titleOf(st)));
      const wRoom=poolishStep?((poolishStep.querySelector('.mob-swait')||{}).textContent||''):'';
      // v0.784: kald poolish er delt i tre faser, så «modnes kaldt» skal IKKE
      // lenger stå under «Lag poolish» — gapet der er romstarten. Kjøleskapet har
      // fått sitt eget steg, og det er DET som skal bære kjøleskapsmerket.
      S.poolishCold=true; S.poolishPauseH=0; mobGen();
      const steps2=[...document.querySelectorAll('#mob-plan-content .mob-step')];
      const t2=st=>(st.querySelector('.mob-stit')||{}).textContent||'';
      const w2=st=>(st.querySelector('.mob-swait')||{}).textContent||'';
      const poolishStep2=steps2.find(st=>/lag poolish/i.test(t2(st)));
      const kjolStep=steps2.find(st=>/poolish i kjøleskapet/i.test(t2(st)));
      const tempStep=steps2.find(st=>/ta poolish ut/i.test(t2(st)));
      const wCold=poolishStep2?w2(poolishStep2):'';
      S.method=orig.method; S.poolishCold=orig.cold; S.poolishPauseH=orig.pause; S.poolishH=orig.ph;
      window._planChosen=true; mobGen();
      return {
        hadPoolishStep:!!poolishStep, hasPause,
        roomSaysRoom: wRoom.toLowerCase().includes('romtemperatur'),
        roomNotFridge: !wRoom.toLowerCase().includes('kjøleskap'),
        // Romstarten skal merkes som romtemperatur, ikke som kulde.
        coldStartSaysRoom: wCold.toLowerCase().includes('romtemperatur'),
        // ...og de to nye fasene skal finnes, med kjøleskapet på sitt eget steg.
        hasFridgeStep: !!kjolStep,
        fridgeStepSaysFridge: kjolStep ? w2(kjolStep).toLowerCase().includes('kjøleskap') : false,
        hasTemperStep: !!tempStep,
        temperStepSaysBench: tempStep ? w2(tempStep).toLowerCase().includes('temperer') : false
      };
    }""")
    ok80 = all(r80.get(k) for k in ['hadPoolishStep','hasPause','roomSaysRoom','roomNotFridge',
                                    'coldStartSaysRoom','hasFridgeStep','fridgeStepSaysFridge',
                                    'hasTemperStep','temperStepSaysBench'])
    results.append(('poolish_ferment_wait_labelled_room_temp_not_fridge', ok80, r80))

    # v0.784: kald poolish sto som ETT steg med loc:'benk'. Q10-modellen leser
    # nettopp `loc` (engine.js: stepTempC), så alle 18 timene ble regnet som 22°C
    # der 13,5 av dem er 3°C — belastningen ble ~2× for høy, og med gjærtesten på
    # ga det omtrent halv gjærmengde. Målt før fiksen: 27,4 t mot 14,3 t riktig.
    #
    # Testen regner den GAMLE feilen side om side med den nye kjeden: samme steg,
    # men med kjøleskapsfasen satt tilbake til 'benk'. Setter noen loc tilbake,
    # faller differansen til null og testen ryker. Den sjekker også at
    # tempereringen tas AV poolishens timer — legges den oppå, blir planen lengre
    # enn brukeren valgte, og fasesummen sprekker.
    r152 = page.evaluate("""() => {
      const orig={m:S.method,c:S.poolishCold,ph:S.poolishH,pp:S.poolishPauseH,cold:S.cold,temp:S.temp,fr:S.fridgeC,mo:S.mode};
      S.method='poolish'; S.poolishCold=true; S.poolishH=18; S.poolishPauseH=0;
      S.cold=24; S.temp=22; S.fridgeC=3; S.mode='start';
      const steps=rawSteps(new Date(2026,7,1,12,0));
      const idx=re=>steps.findIndex(s=>re.test(s.title));
      const iLag=idx(/lag poolish/i), iKjol=idx(/poolish i kjøleskapet/i),
            iTemp=idx(/ta poolish ut/i), iMix=idx(/bland ferdig deig|elt ferdig deig/i);
      let res={funnetAlle:false};
      if(iLag>=0&&iKjol>=0&&iTemp>=0&&iMix>=0){
        const t=i=>new Date(steps[i].at).getTime();
        const romH=(t(iKjol)-t(iLag))/36e5, kjolH=(t(iTemp)-t(iKjol))/36e5, tempH=(t(iMix)-t(iTemp))/36e5;
        const ekte=fermentLoadHours(steps);
        // Nøyaktig den gamle feilen: kjøleskapsfasen tilbake på benken.
        const somFor=fermentLoadHours(steps.map(s=>
          /poolish i kjøleskapet/i.test(s.title) ? {...s, loc:'benk'} : s));
        res={
          funnetAlle:true, romH, kjolH, tempH, ekte, somFor,
          rekkefolge: iLag<iKjol && iKjol<iTemp && iTemp<iMix,
          locKjede: [steps[iLag].loc,steps[iKjol].loc,steps[iTemp].loc].join(','),
          // Fasene summerer til poolishH: tempereringen tas AV timene, ikke i tillegg.
          fasesumStemmer: Math.abs((romH+kjolH+tempH)-S.poolishH)<0.02,
          kjolFasenErEkte: kjolH>4,
          tempererFor: tempH>=1,
          // De kalde timene skal faktisk telle kaldt i Q10-modellen.
          kaldTellerKaldt: (somFor-ekte)>8
        };
      }
      S.method=orig.m; S.poolishCold=orig.c; S.poolishH=orig.ph; S.poolishPauseH=orig.pp;
      S.cold=orig.cold; S.temp=orig.temp; S.fridgeC=orig.fr; S.mode=orig.mo;
      return res;
    }""")
    ok152 = (r152.get('funnetAlle') and r152.get('rekkefolge')
             and r152.get('locKjede') == 'benk,kjol,benk'
             and r152.get('fasesumStemmer') and r152.get('kjolFasenErEkte')
             and r152.get('tempererFor') and r152.get('kaldTellerKaldt'))
    results.append(('cold_poolish_is_modelled_where_the_dough_actually_stands', ok152, r152))

    # v0.786: kald poolish gikk i 6-timerssteg, og kjøleskapstiden gjør det også.
    # To 6-timersrastre summerer til ett 6-timersraster, så uansett hvor mange
    # kombinasjoner Smart-plan prøvde, fantes det bare FIRE klokkeslett i døgnet
    # å begynne poolishen på. Målt på steketid fredag 19:00: 05:40, 11:40, 17:40
    # og 23:40 — to av dem ubrukelige. Det så ut som en dum planlegger; det var
    # et for grovt raster.
    #
    # Testen spør appen selv hvilke starttider som er nåbare, og krever at
    # rasteret er finere enn 6 timer. Settes steget tilbake til 6, faller
    # avstanden mellom naboene til 6 timer og antallet til fire.
    r153 = page.evaluate("""() => {
      const orig={m:S.method,c:S.poolishCold,ph:S.poolishH,pp:S.poolishPauseH,cold:S.cold,mo:S.mode};
      S.method='poolish'; S.poolishCold=true; S.poolishPauseH=0; S.mode='end';
      const anchor=new Date('2026-08-14T19:00:00');   // fredag 19:00 — verste målte
      const min=new Set();
      for(const p of poolishColdHours()){
        for(let c=24;c<=96;c+=6){
          S.poolishH=p; S.cold=c;
          let st=null; try{ st=stepsForAnchor(anchor); }catch(e){ continue; }
          if(!st||!st.length) continue;
          const d=new Date(st[0].at);
          min.add(d.getHours()*60+d.getMinutes());
        }
      }
      S.method=orig.m; S.poolishCold=orig.c; S.poolishH=orig.ph;
      S.poolishPauseH=orig.pp; S.cold=orig.cold; S.mode=orig.mo;
      const sortert=[...min].sort((a,b)=>a-b);
      let minsteGap=Infinity;
      for(let i=1;i<sortert.length;i++) minsteGap=Math.min(minsteGap,sortert[i]-sortert[i-1]);
      const brukbare=sortert.filter(m=>m>=7*60 && m<23*60);
      return {antall:sortert.length, minsteGapMin:minsteGap, brukbare:brukbare.length,
              klokke:sortert.map(m=>String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0'))};
    }""")
    ok153 = (r153.get('antall',0) >= 8
             and r153.get('minsteGapMin',999) <= 180      # finere enn 6-timersrasteret
             and r153.get('brukbare',0) >= 5)             # var 2 før
    results.append(('cold_poolish_start_times_are_finer_than_a_six_hour_grid', ok153, r153))

    # v0.787: den gamle vannformelen (3×maal − rom − mel − friksjon) hadde ikke
    # noe ledd for fordeigen, og en fordeig er halve deigen. Maalt over de aatte
    # metodene: den traff EKSAKT paa hver metode uten fordeig og bommet paa hver
    # metode med — poolish rom +2,3°, biga +1,2°, mania −4,3°, kald poolish −10,3°.
    # Ingen test fanget det, fordi ingen test regnet ut hva anbefalingen faktisk
    # foerer til.
    #
    # Denne gjor nettopp det: den tar appens egen vannanbefaling, regner
    # varmebalansen UAVHENGIG av calcWaterTempC (masse × varmekapasitet ×
    # temperatur, vann holder 4,186 mot melets 1,8 kJ/kg·K), og krever at
    # resultatet lander i baandet. Settes formelen tilbake, faller fordeigs-
    # metodene ut med en gang.
    r154 = page.evaluate("""() => {
      const sv={m:S.method,t:S.type,mo:S.mode,tp:S.temp,km:S.kjokkenmaskin,mel:S.mel,
                hy:S.hydro,pc:S.poolishCold,ph:S.poolishH,pa:S.poolishAndel,pp:S.poolishPauseH,c:S.cold};
      const CF=1.8, CW=4.186;
      const scen=[];
      for(const km of ['ankarsrum','manuell','annen'])
        for(const tp of [18,22,26]){
          scen.push({navn:'standard',   km, tp, s:{method:'standard',cold:48}});
          scen.push({navn:'poolish rom 50',km,tp,s:{method:'poolish',poolishCold:false,poolishH:14,poolishAndel:0.5,cold:24}});
          scen.push({navn:'poolish rom 30',km,tp,s:{method:'poolish',poolishCold:false,poolishH:14,poolishAndel:0.3,cold:24}});
          scen.push({navn:'poolish kald 50',km,tp,s:{method:'poolish',poolishCold:true,poolishH:18,poolishAndel:0.5,cold:24}});
          scen.push({navn:'poolish kald 30',km,tp,s:{method:'poolish',poolishCold:true,poolishH:18,poolishAndel:0.3,cold:24}});
          scen.push({navn:'biga',       km, tp, s:{method:'biga',bigaH:18,cold:48}});
        }
      const bom=[];
      for(const sc of scen){
        Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
        S.type='napoletana'; S.mode='start'; S.mel=500; S.hydro=65;
        S.kjokkenmaskin=sc.km; S.temp=sc.tp; Object.assign(S,sc.s);
        const vann=calcWaterTempC(23);
        const fd=fordeigVedBlanding();
        const totMel=S.mel, totVann=Math.round(S.mel*S.hydro/100);
        const k=[];
        if(fd){
          k.push([fd.melG/1000,CF,fd.tempC],[fd.vannG/1000,CW,fd.tempC],
                 [(totMel-fd.melG)/1000,CF,S.temp],[(totVann-fd.vannG)/1000,CW,vann]);
        }else{
          k.push([totMel/1000,CF,S.temp],[totVann/1000,CW,vann]);
        }
        const C=k.reduce((a,[m,c])=>a+m*c,0), E=k.reduce((a,[m,c,t])=>a+m*c*t,0);
        const deig=E/C+friksjonC();
        const iBaand=(deig>=21 && deig<=25);
        // Naar fysikken ikke rekker fram, er kravet at appen SIER det — ikke at
        // den skriver et tall som later som den traff. To hjorner av 54 er ekte
        // grenser: 50 % romtemperert poolish i et 26°C kjokken, og haandelting i
        // et 18°C kjokken. Der skal setningen navne avviket.
        const sier=deigTempSetning();
        const sierFra=/varmere enn|kjøligere enn|warmer than|cooler than/.test(sier);
        // Forbeholdet er BARE gyldig naar ingen tillatt vanntemperatur (4-38°C)
        // kunne truffet. Uten dette kravet blir setningen en bakvei: en hvilken
        // som helst gal vannanbefaling ville bestaatt saa lenge appen beklaget seg.
        let fantesBedre=false;
        for(let w=4; w<=38 && !fantesBedre; w++){
          const kk=k.slice(0,-1).concat([[k[k.length-1][0],CW,w]]);
          const CC=kk.reduce((a,x)=>a+x[0]*x[1],0), EE=kk.reduce((a,x)=>a+x[0]*x[1]*x[2],0);
          const d2=EE/CC+friksjonC();
          if(d2>=22 && d2<=24) fantesBedre=true;
        }
        if(!iBaand && fantesBedre) bom.push(`${sc.navn} ${sc.km} ${sc.tp}°: ${deig.toFixed(1)}° men et vann i 4-38 traff (valgte ${vann}°)`);
        if(!iBaand && !fantesBedre && !sierFra) bom.push(`${sc.navn} ${sc.km} ${sc.tp}°: ${deig.toFixed(1)}° uten forbehold (vann ${vann}°)`);
        // ...og motsatt: staar forbeholdet der uten grunn, er det en falsk alarm.
        if(iBaand && sierFra && Math.abs(deig-23)<1.4) bom.push(`${sc.navn} ${sc.km} ${sc.tp}°: falskt forbehold ved ${deig.toFixed(1)}°`);
      }
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      S.method=sv.m;S.type=sv.t;S.mode=sv.mo;S.temp=sv.tp;S.kjokkenmaskin=sv.km;
      S.mel=sv.mel;S.hydro=sv.hy;S.poolishCold=sv.pc;S.poolishH=sv.ph;
      S.poolishAndel=sv.pa;S.poolishPauseH=sv.pp;S.cold=sv.c;
      return {antall:scen.length, bom:bom.slice(0,8), antallBom:bom.length};
    }""")
    ok154 = (r154.get('antall',0) >= 50 and r154.get('antallBom',1) == 0)
    results.append(('recommended_water_lands_the_dough_in_band_for_every_method', ok154, r154))

    # v0.787: poolish-andelen ble variabel. Ved 50 % er poolishens mel og det
    # gjenvaerende melet like store, og steg-teksten brukte derfor SAMME tall til
    # begge - en likhet som holdt saa lenge andelen var laast. Ved 30 % ville det
    # bedt om 150g mel i blandesteget der svaret er 350g, og oppskriften ville
    # mistet 200 gram mel uten at noen sum sa fra.
    r155 = page.evaluate("""() => {
      const sv={m:S.method,pa:S.poolishAndel,pc:S.poolishCold,ph:S.poolishH,c:S.cold,mo:S.mode};
      const ut={};
      for(const a of [0.5,0.3]){
        Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
        S.mode='start'; S.method='poolish'; S.poolishCold=true; S.poolishH=18;
        S.cold=24; S.mel=500; S.hydro=65; S.temp=22; S.type='napoletana'; S.poolishAndel=a;
        const r=R(), sp=poolishSplit(r);
        const steps=rawSteps(new Date(2026,7,1,12,0));
        const mix=steps.find(s=>/bland ferdig deig/i.test(s.title));
        const lag=steps.find(s=>/lag poolish/i.test(s.title));
        ut[a]={pool:sp.pool, restMel:sp.restMel, rest:sp.rest,
               melSum:sp.pool+sp.restMel, vannSum:sp.pool+sp.rest,
               totMel:r.flour, totVann:r.water, temperMin:poolishTemperMin(),
               // Blandesteget skal be om RESTEN av melet, poolishsteget om sin egen andel.
               mixNevnerRest: mix ? mix.desc.includes(sp.restMel+'g mel') : false,
               mixNevnerIkkePool: mix ? !mix.desc.includes(sp.pool+'g mel') : false,
               lagNevnerPool: lag ? lag.desc.includes(sp.pool+'g mel') : false};
      }
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      S.method=sv.m;S.poolishAndel=sv.pa;S.poolishCold=sv.pc;S.poolishH=sv.ph;S.cold=sv.c;S.mode=sv.mo;
      return ut;
    }""")
    def _andelOK(d, pool, restMel):
        # mixNevnerIkkePool kan bare kreves der de to tallene FAKTISK er ulike —
        # ved 50 % er begge 250, og det er nettopp den likheten som skjulte feilen.
        skiller = (d['mixNevnerIkkePool'] if pool != restMel else True)
        return (d and d['pool']==pool and d['restMel']==restMel
                and d['melSum']==d['totMel'] and d['vannSum']==d['totVann']
                and d['mixNevnerRest'] and skiller and d['lagNevnerPool'])
    ok155 = (_andelOK(r155.get('0.5'), 250, 250) and _andelOK(r155.get('0.3'), 150, 350)
             and r155.get('0.5',{}).get('temperMin')==180
             and r155.get('0.3',{}).get('temperMin')==120)
    results.append(('poolish_share_splits_flour_and_water_without_losing_any', ok155, r155))


# v0.837: RENT KUTT — ingen test flyttet eller omdøpt, kun et nytt kuttpunkt
# (samme disiplin som gruppene selv, v0.789). vinkedelen av gruppe 4 — wave_travel alene er 15 av gruppens 16 sekunder (ren venting mot ekte kamerastrøm).
# Segmentet starter fra DEF som alle andre (reset i run_behavioral_tests),
# og kan dermed shardes alene i parallellkjøringen.
def _atferd_4b(page, results):

    # v0.788: «litt vanskelig aa treffe» — meldt inn fra kjokkenet. Sveip over
    # terskel × reise × varighet viste at kravet var dyrere enn det var verdt:
    # ved 700 ms krevde 0,28 at haanda krysset 41 % av bildet, 0,20 klarte seg
    # med 31 %, 0,16 med 19 %. Og INGEN av de fire scenariene som ikke skal
    # utlose (5 s drift, skjelv, haand inn/ut, fram-tilbake 40 px) slo ut helt
    # ned til 0,12 — stoygulvet er drift-vernet, ikke reisen.
    #
    # Testen maaler det brukeren faktisk lovet: samme vink skal bli godtatt paa
    # en kortere innstilling og avvist paa en lengre. Maalt 3/3 og 0/3 over tre
    # forsok per rute, saa marginene er ekte og ikke sampling-flaks.
    r156 = page.evaluate("""async () => {
      const c=document.createElement('canvas'); c.width=320; c.height=240;
      const g=c.getContext('2d'); let hx=null;
      const tegn=()=>{ g.fillStyle='#eee'; g.fillRect(0,0,320,240);
        if(hx!==null){ g.fillStyle='#111'; g.fillRect(hx-45,80,90,80); } };
      tegn();
      try{ localStorage.setItem('pizzaSensorInfo','1'); }catch(e){}
      const ekteGUM=navigator.mediaDevices.getUserMedia;
      navigator.mediaDevices.getUserMedia=async()=>c.captureStream(30);
      const reiseFør=vinkReiseNavn();
      window._planChosen=true; setLayout('mob');
      if(!(window._steps||[]).length) window._steps=stepsForAnchor(new Date(2027,2,3,10,0));
      openFocus(); focusGoto(0);
      const org=window.vinkUtløst; let truffet=null;
      window.vinkUtløst=r=>{ truffet=r; };
      vinkStart(c.captureStream(30));
      await new Promise(r=>setTimeout(r,400));
      const vink=async(px)=>{
        hx=null; tegn(); await new Promise(r=>setTimeout(r,500));
        VINK.spor=[]; VINK.ring=[]; VINK.sistUtløst=0; truffet=null;
        const steg=16;
        for(let i=0;i<=steg;i++){ hx=160-px/2+px*(i/steg); tegn();
          await new Promise(r=>setTimeout(r,700/steg)); }
        for(let i=0;i<8;i++){ tegn(); await new Promise(r=>setTimeout(r,50)); }
        return truffet!==null;
      };
      // v0.789: enkeltmaaling var for tynn. 100 px er 31 % reise mot «lang» sin
      // 28 % — tre prosentpoengs margin, og under full suite (etter 150 andre
      // tester) driver bildetakten nok til aa vippe den. Testen feilet en gang
      // og var gronn ved omkjoring, altsaa nettopp den ustabiliteten vi bygde
      // den nattlige stabilitetssjekken for aa se. Naa: tre forsok, flertall
      // avgjor - samme metode som kalibreringen brukte da tallene ble valgt.
      const flertall=async(px)=>{
        let ja=0;
        for(let k=0;k<3;k++) if(await vink(px)) ja++;
        return ja>=2;
      };
      const m={};
      for(const n of ['kort','normal','lang']){
        setVinkReise(n);
        m[n]={verdi:vinkReise(), px100:await flertall(100)};
      }
      // Valget skal overleve en omstart av detektoren (det ligger i localStorage).
      setVinkReise('kort'); vinkStopp(); vinkStart(c.captureStream(30));
      const husket=vinkReiseNavn();
      // Ugyldig verdi skal ikke kunne velte det til noe udefinert.
      setVinkReise('tull'); const etterTull=vinkReiseNavn();
      vinkStopp(); window.vinkUtløst=org; setVinkReise(reiseFør); closeFocus();
      navigator.mediaDevices.getUserMedia=ekteGUM;
      return {m, husket, etterTull, standard:VINK_REISER['normal']};
    }""")
    _m = r156.get('m', {})
    ok156 = (
      # De tre innstillingene er reelt forskjellige, ikke tre navn paa samme tall.
      _m.get('kort',{}).get('verdi') == 0.16
      and _m.get('normal',{}).get('verdi') == 0.20
      and _m.get('lang',{}).get('verdi') == 0.28
      and r156.get('standard') == 0.20
      # 100 px (31 %): godtas paa kort og normal, avvises paa lang. Det er den
      # brukerrettede paastanden - samme vink, ulikt svar avhengig av valget.
      # Skillet kort/normal star bare paa verdiene over: det krever et vink saa
      # naer terskelen at maalingen blir mer ustabil enn den er verdt.
      and _m.get('kort',{}).get('px100') is True
      and _m.get('normal',{}).get('px100') is True
      and _m.get('lang',{}).get('px100') is False
      # Valget huskes, og tull velter det ikke.
      and r156.get('husket') == 'kort'
      and r156.get('etterTull') == 'kort'
    )
    results.append(('wave_travel_setting_actually_changes_what_is_accepted', ok156, r156))

    # v0.697 (Claude-oppskriftsgjennomgang): fire funn.
    # Funn 4: forme-steget og kald-heving-steget delte ordrett WHY.fk. Forme-steget
    #   har nå egen WHY.form (om runding/emner), ulik kald-hevingens WHY.fk.
    # Funn 2: poolish-gjæren trukket ned i den lange enden (15–16t); 14t uendret 1.0×.
    # Funn 1: TIP.intoFridge har fått råd om å øke gjæren ~25–30 % ved kaldt kjøleskap.
    # Temp: kjøleskapstemp harmonisert til 2–5°C i WHY.fk (var 2–8°C).
    r81 = page.evaluate("""() => {
      const orig={method:S.method,oven:S.oven,ph:S.poolishH,type:S.type,cold:S.poolishCold};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='standard'; S.mode='start'; mobGen();
      const steps=window._steps||[];
      const form=steps.find(s=>/Form emner/i.test(s.title));
      const cold=steps.find(s=>/^Kjøleskapsheving$/i.test(s.title));
      const formWhy=form?form.why:''; const coldWhy=cold?cold.why:'';
      const whyDistinct = !!formWhy && !!coldWhy && formWhy!==coldWhy;
      const formAboutRounding = /rund/i.test(formWhy);
      // v0.699: fermenteringstemp strammet til den kaldeste sonen (2–4°C), der
      // deigen faktisk skal stå. Ikke 2–5/2–8 (for varmt) eller det tidligere 0–4.
      const fkTemp = WHY.fk.includes('2–4°C') && !WHY.fk.includes('2–5°C') && !WHY.fk.includes('2–8°C') && !WHY.fk.includes('0–4°C');
      // v0.698: den private +25–30 %-gjærregelen fjernet fra delt tips; termometer-
      // rådet beholdt; ingen usammenhengende «kaldere enn det»-logikk. v0.699:
      // plasseringsråd (kaldeste sone / unngå døra) bygget inn.
      const fridgeTip = /termometer/.test(TIP.intoFridge)
        && !/25–30/.test(TIP.intoFridge) && !/øk gjæren/i.test(TIP.intoFridge)
        && !/kaldere enn det/i.test(TIP.intoFridge)
        && /grønnsakskuff/i.test(TIP.intoFridge) && /(døra|kjøleskapsdør)/i.test(TIP.intoFridge);
      S.method='poolish'; S.poolishCold=false;
      S.poolishH=14; const m14=prefermentYeastMult();
      S.poolishH=15; const m15=prefermentYeastMult();
      S.poolishH=16; const m16=prefermentYeastMult();
      S.method=orig.method;S.oven=orig.oven;S.poolishH=orig.ph;S.type=orig.type;S.poolishCold=orig.cold; mobGen();
      return { whyDistinct, formAboutRounding, fkTemp, fridgeTip, m14, m15, m16 };
    }""")
    ok81 = (
      r81['whyDistinct'] and r81['formAboutRounding'] and r81['fkTemp'] and r81['fridgeTip'] and
      r81['m14'] == 1.0 and r81['m15'] < r81['m14'] and r81['m16'] < 0.85
    )
    results.append(('recipe_review_fixes_form_why_yeast_curve_temp_tip', ok81, r81))

    # Funn 3: bake-steget viste «45 min» pizzastein-forvarming også for PIZZAOVN, der
    # dekket er varmt på ~15–20 min. Nå ovnstype-bevisst: pizzaovn nevner ~15–20 min
    # og ikke «45 min»; vanlig ovn beholder «45 min» (som er riktig der).
    r82 = page.evaluate("""() => {
      const orig={oven:S.oven,method:S.method,type:S.type};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='standard';
      S.oven='pizza'; mobGen();
      let steps=window._steps||[];
      let bake=steps.find(s=>/Strekk og stek/i.test(s.title));
      const pizzaText=bake?((bake.tip||'')+' '+((bake.substeps||[]).join(' '))):'';
      S.oven='vanlig'; mobGen();
      steps=window._steps||[];
      bake=steps.find(s=>/Strekk og stek/i.test(s.title));
      const regText=bake?((bake.tip||'')+' '+((bake.substeps||[]).join(' '))):'';
      S.oven=orig.oven;S.method=orig.method;S.type=orig.type; mobGen();
      return {
        pizzaNo45: !/45\\s*min/.test(pizzaText),
        pizzaMentionsFastPreheat: /15–20/.test(pizzaText),
        regHas45: /45\\s*min/.test(regText)
      };
    }""")
    ok82 = all(r82.get(k) for k in ['pizzaNo45','pizzaMentionsFastPreheat','regHas45'])
    results.append(('bake_preheat_tip_oven_aware_pizza_vs_regular', ok82, r82))

    # v0.711 (oppskriftsgjennomgang): steg 2 (standard/Ankarsrum) motsa seg selv om
    # salt-tidspunktet — desc «elt i 3 min. Tilsett deretter salt» og substeps «2–3 min»,
    # men «Hvorfor» (whySg) sa «etter ca. 5 min elting». Harmonisert til ~3 min: nå
    # samsvarer desc og why, og why nevner ikke lenger 5 min.
    r83b = page.evaluate("""() => {
      const orig={method:S.method,km:S.kjokkenmaskin,type:S.type,cold:S.cold};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='standard'; S.kjokkenmaskin='ankarsrum'; S.mode='start'; S.cold=24; mobGen();
      const s=(window._steps||[]).find(x=>/Tilsett gjær og salt/i.test(x.title));
      const desc=s?s.desc:''; const why=s?s.why:'';
      S.method=orig.method;S.kjokkenmaskin=orig.km;S.type=orig.type;S.cold=orig.cold; mobGen();
      return {
        hadStep:!!s,
        descSalt3:/elt i 3 min\\. Tilsett deretter/.test(desc),
        whySalt3:/etter ca\\. 3 min elting/.test(why),
        whyNot5:!/5 min elting/.test(why)
      };
    }""")
    ok83b = all(r83b.get(k) for k in ['hadStep','descSalt3','whySalt3','whyNot5'])
    results.append(('standard_mix_step_salt_timing_consistent_desc_and_why', ok83b, r83b))

    # v0.712 (F16): temperer-stegets tips (TIP.benchTemper) sa «gi dem mer tid før du
    # former» / «form og stek» — men emnene formes FØR kjøleskapet; etter temperering
    # strekker/åpner du bare og steker. Byttet til strekke-språk. Deles av standard-
    # halens «Ta ut av kjøleskap» og Kveldsdeigs «Ta ut og temperer».
    r83c = page.evaluate("""() => {
      const orig={method:S.method,type:S.type,cold:S.cold,kh:S.kveldH};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='standard'; S.mode='start'; S.cold=24; mobGen();
      const std=(window._steps||[]).find(x=>/Ta ut av kjøleskap/i.test(x.title));
      S.method='kveld'; S.kveldH=10; mobGen();
      const kv=(window._steps||[]).find(x=>/Ta ut og temperer/i.test(x.title));
      S.method=orig.method;S.type=orig.type;S.cold=orig.cold;S.kveldH=orig.kh; mobGen();
      const good=t=>!!t && /strekker og steker/.test(t) && /strekk og stek/.test(t) && !/før du former/.test(t) && !/form og stek/.test(t);
      return { hadStd:!!std, hadKv:!!kv, stdOk:good(std&&std.tip), kvOk:good(kv&&kv.tip) };
    }""")
    ok83c = all(r83c.get(k) for k in ['hadStd','hadKv','stdOk','kvOk'])
    results.append(('temper_tip_uses_stretch_not_form_after_chilling', ok83c, r83c))

    # v0.700 (oppskriftsgjennomgang): poolish-blandesteget er satt av 20 min, men
    # teksten sier «Elt totalt 10–12 min» — planens «20 min» og eltetiden kunne
    # virke motstridende. La til presisering (mixWorkNote) om at 20 min er samlet
    # arbeidstid, uten å fjerne den faktiske eltetiden.
    r83 = page.evaluate("""() => {
      const orig={method:S.method,km:S.kjokkenmaskin,type:S.type};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='poolish'; S.kjokkenmaskin='ankarsrum'; S.mode='start'; mobGen();
      const s=(window._steps||[]).find(x=>/bland ferdig deig/i.test(x.title));
      const desc=s?s.desc:'';
      const kneadTime=/Elt totalt 10–12 min/.test(desc);
      const workNote=/samlet arbeidstid/.test(desc) && /Selve eltingen/.test(desc);
      S.method=orig.method;S.kjokkenmaskin=orig.km;S.type=orig.type; mobGen();
      return { hadStep:!!s, kneadTime, workNote };
    }""")
    ok83 = all(r83.get(k) for k in ['hadStep','kneadTime','workNote'])
    results.append(('poolish_mix_step_clarifies_work_time_vs_knead_time', ok83, r83))

    # v0.701: kjøleskapspause-steget sa både «tåler noen timer kaldt» OG «maks 18
    # timer» — selvmotsigende, siden 18 timer ikke er «noen timer». Teksten er nå
    # konsistent: kulda pauser gjæringen, poolishen holder seg en god stund (maks 18t).
    r84 = page.evaluate("""() => {
      const orig={method:S.method,pause:S.poolishPauseH,ph:S.poolishH,type:S.type};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='poolish'; S.poolishCold=false; S.poolishPauseH=6; S.poolishH=14; S.mode='start'; mobGen();
      const s=(window._steps||[]).find(x=>/kjøleskapspause/i.test(x.title));
      const why=s?s.why:'';
      S.method=orig.method;S.poolishPauseH=orig.pause;S.poolishH=orig.ph;S.type=orig.type; mobGen();
      return { hadPause:!!s, mentions18:/18 timer/.test(why), noFewHours:!/noen timer kaldt/.test(why) };
    }""")
    ok84 = all(r84.get(k) for k in ['hadPause','mentions18','noFewHours'])
    results.append(('poolish_cold_pause_why_internally_consistent', ok84, r84))

    # v0.702: kjøleskapspausen er passiv (deigen venter), men STARTEN krever at du er
    # hjemme og setter bollen i kjøleskapet. Den er nå merket needsPresence, så den
    # (1) teller i Smart-planens ledig-tid-scoring, (2) får ⚠-flagg / full advarsel
    # som et aktivt steg, og (3) får den eksisterende «fortsett likevel»-ignorer­knappen.
    # Vanlige passive steg (gjæring, kjøleskapsheving) telles fortsatt IKKE.
    r85 = page.evaluate("""() => {
      const savedSched=window._pizzatidSchedule, savedSteps=window._steps;
      const savedS={method:S.method,type:S.type,ph:S.poolishH,mode:S.mode,pause:S.poolishPauseH};
      window._pizzatidSchedule=defaultPizzatidSchedule(); // hverdag ledig 16–23:30 + 06:30–08
      const friBusy=new Date(2026,7,7,10,40,0); // fredag 7. aug 2026, 10:40 = opptatt-vindu
      const pause={at:friBusy,passive:true,needsPresence:true,title:'🧊 Kjøleskapspause'};
      const plain={at:friBusy,passive:true,title:'Poolish gjærer'};
      // 1) Smart-plan-scoring teller pausen, men ikke et vanlig passivt steg
      const scorePause=scorePizzatidWindows([pause]);
      const scorePlain=scorePizzatidWindows([plain]);
      // 2) konflikt-oppdaging (flagg/advarsel) finner pausen som «busy», ikke plain
      const fc=firstStepConflict([pause]); const fcPlain=firstStepConflict([plain]);
      // 3) full advarsel for pausen har ignorer-knappen (acceptStepConflict)
      S.method='poolish'; S.type='napoletana'; S.poolishH=14; S.mode='start'; S.poolishPauseH=0;
      window._steps=[pause];
      let warn=''; try{ warn=activeStepTimeWarningHTML(); }catch(e){ warn='ERR:'+e; }
      window._steps=savedSteps; window._pizzatidSchedule=savedSched;
      S.method=savedS.method;S.type=savedS.type;S.poolishH=savedS.ph;S.mode=savedS.mode;S.poolishPauseH=savedS.pause;
      return {
        scorePause, scorePlain,
        fcBusy: !!(fc && fc.win && fc.win.id==='busy'),
        fcPlainNull: fcPlain===null,
        warnHasIgnore: /acceptStepConflict/.test(warn) && /Kj\\u00f8leskapspause/.test(warn)
      };
    }""")
    ok85 = (
      r85['scorePause']==1 and r85['scorePlain']==0 and
      r85['fcBusy'] and r85['fcPlainNull'] and r85['warnHasIgnore']
    )
    results.append(('cold_pause_start_counts_as_presence_needed_with_ignore', ok85, r85))

    # v0.703: konflikt-flagget i Tidsplanen har nå en inline «Ignorer»-knapp, så den
    # virker uansett om du kom via Smart-plan (som lander på Tidsplan, ikke Sjekk).
    # Samme _acceptedConflicts-nøkkel som Sjekk-panelets «fortsett likevel» → delt
    # tilstand. Å ignorere skjuler nettopp det stegets flagg (men ikke senere steg).
    r86 = page.evaluate("""() => {
      const savedSched=window._pizzatidSchedule, savedChosen=window._planChosen;
      const savedS={method:S.method,type:S.type,ph:S.poolishH,mode:S.mode,pause:S.poolishPauseH,cold:S.poolishCold};
      _acceptedConflicts.clear();
      window._pizzatidSchedule={mon:[],tue:[],wed:[],thu:[],fri:[],sat:[],sun:[]}; // ingen ledig tid → aktive steg blir «busy»
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='poolish'; S.poolishCold=false; S.poolishPauseH=6; S.poolishH=14; S.mode='start';
      mobShowTab('plan'); mobGen();
      const plan=()=>document.getElementById('mob-plan-content');
      const before=plan().innerHTML;
      const m=before.match(/acceptStepConflict\\('([^']+)'\\)/);
      const key=m?m[1]:null;
      const hasIgnoreBtn=/>Ignorer<\\/button>/.test(before) && /acceptStepConflict\\(/.test(before);
      if(key) acceptStepConflict(key); // acceptStepConflict re-tegner selv
      const after=plan().innerHTML;
      const thatFlagGone = key ? !after.includes("acceptStepConflict('"+key+"')") : false;
      _acceptedConflicts.clear(); window._pizzatidSchedule=savedSched; window._planChosen=savedChosen;
      S.method=savedS.method;S.type=savedS.type;S.poolishH=savedS.ph;S.mode=savedS.mode;S.poolishPauseH=savedS.pause;S.poolishCold=savedS.cold;
      mobGen();
      return { hasIgnoreBtn, keyFound:!!key, thatFlagGone };
    }""")
    ok86 = all(r86.get(k) for k in ['hasIgnoreBtn','keyFound','thatFlagGone'])
    results.append(('plan_conflict_flag_has_inline_ignore_button', ok86, r86))

    # v0.704: «Kopier oppskrift»-prompten ber nå også om interne inkonsistenser
    # (tekst/tall som motsier hverandre), med et anker-vern: vurder mot det som
    # faktisk står, ikke mot bransjenormer. (Fanger opp klassen av feil de siste
    # gjennomgangene faktisk fant, og demper støyen fra ekstern-norm-pirk.)
    r87 = page.evaluate("""() => {
      const savedS={method:S.method,type:S.type,mode:S.mode};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='poolish'; S.mode='start'; mobShowTab('plan'); mobGen();
      let captured='', orig=null;
      try{
        if(!navigator.clipboard){ Object.defineProperty(navigator,'clipboard',{value:{},configurable:true}); }
        orig=navigator.clipboard.writeText;
        navigator.clipboard.writeText=(t)=>{ captured=t; return Promise.resolve(); };
      }catch(e){}
      try{ copyP(window._steps||[]); }catch(e){ captured='ERR:'+e; }
      try{ if(orig) navigator.clipboard.writeText=orig; }catch(e){}
      S.method=savedS.method;S.type=savedS.type;S.mode=savedS.mode; mobGen();
      return {
        // v0.749: ordlyden ble delt i to deler («interne motsigelser», «ikke mot
        // bransjenormer eller antatt praksis»). Kravet er det samme, så mønstrene
        // godtar begge formuleringene — det er intensjonen som er festet her.
        hasInconsistency: /interne (motsigelser|inkonsistenser)/.test(captured),
        hasAnchorGuard: /ikke mot (generelle )?bransjenormer/.test(captured),
        stillHasInputs: /Hydrering/.test(captured) && /INGREDIENSER/.test(captured)
      };
    }""")
    ok87 = all(r87.get(k) for k in ['hasInconsistency','hasAnchorGuard','stillHasInputs'])
    results.append(('copy_prompt_asks_for_internal_inconsistencies_with_anchor_guard', ok87, r87))

    # v0.705: Smart-plan-resultatet er en sammenligningstabell (vinner + inntil 2
    # alternativer). Hver konflikt viser HVA/NÅR/HVOR MYE arbeid: vinneren «✓ alt
    # passer», alternativene sitt ene konfliktsteg («Ta ut av kjøleskap») med grønt
    # «raskt gjort»-merke (dur 0 = kjapt, kan gjøres hjemmefra). Alt-rader er
    # tappbare (applyBetaResult). conflictIsQuick: dur 0/passiv = kjapt, dur>1 = aktivt.
    r88 = page.evaluate("""() => {
      const savedSched=window._pizzatidSchedule;
      const savedS={type:S.type,mel:S.mel,hydro:S.hydro,temp:S.temp,gjaer:S.gjaer,km:S.kjokkenmaskin,oven:S.oven};
      window._pizzatidSchedule=defaultPizzatidSchedule();
      S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.gjaer='torr'; S.kjokkenmaskin='ankarsrum'; S.oven='pizza';
      let a=new Date(2027,7,1,18,0); while(a.getDay()!==5) a.setDate(a.getDate()+1); // fredag 18:00 langt frem → alt feasible
      const d=document.createElement('div'); d.id='__t88'; document.body.appendChild(d);
      let err='';
      try{ renderResultBlock('__t88','fre 18:00', a.toISOString()); }catch(e){ err=''+e; }
      const h=d.innerHTML; d.remove();
      const qkTouch=conflictIsQuick({dur:0}), qkActive=conflictIsQuick({dur:20}), qkPassive=conflictIsQuick({passive:true,dur:360});
      window._pizzatidSchedule=savedSched;
      S.type=savedS.type;S.mel=savedS.mel;S.hydro=savedS.hydro;S.temp=savedS.temp;S.gjaer=savedS.gjaer;S.kjokkenmaskin=savedS.km;S.oven=savedS.oven;
      // v0.707 (skisse 3): hvert valg er et .beta-card med egen «Bruk denne»-knapp
      // (indeks 0/1/2), og konflikten står i en «når»-linje der tidspunktet er stort
      // (.beta-when-big). Isoler første alternativ-kort og sjekk rekkefølge innen det:
      // metode (beta-m) → tid (beta-when-big) → knapp (beta-use).
      const parts=h.split('class=\"beta-card');
      const altCard=parts[2]||''; // parts[1]=vinner, parts[2]=første alternativ
      const orderInCard = altCard.indexOf('beta-m')>=0
        && altCard.indexOf('beta-when-big')>altCard.indexOf('beta-m')
        && altCard.indexOf('beta-use')>altCard.indexOf('beta-when-big');
      const useIdx=[...h.matchAll(/class=\"beta-use[^\"]*\"[^>]*onclick=\"applyBetaResult\\(\\d+,(\\d+)\\)/g)].map(m=>m[1]);
      return {
        noErr: err==='',
        threeCards:(h.match(/class=\"beta-card/g)||[]).length===3,
        // v0.774: indeksene er ikke lenger 0,1,2 — kortene er beste per METODE,
        // og peker på kandidatens plass i results (f.eks. 0,3,5). Kravet er:
        // tre knapper, tre ULIKE mål, vinneren først. At målene er riktige
        // kandidater testes ved faktisk klikk i r144.
        perCardUseButtons: useIdx.length===3 && useIdx[0]==='0' && new Set(useIdx).size===3,
        bigTimeProminent:/beta-when-big/.test(h),             // tidspunktet stort/fremhevet
        confUnderMethod: orderInCard,                          // tid under metoden, ikke ved siden av
        altBtnOutline:/beta-use beta-sec/.test(h),            // alternativer = omriss-knapp
        // v0.708: konflikten er MERKET som konflikt (ikke noe å gjette), og «mer smak»
        // ligger på egen linje så gjæringstallet ikke flyter ut ved siden av et langt navn.
        conflictLabelled:/beta-conf-lbl/.test(h) && /(Utenfor ledig tid|Midt på natten)/.test(h),
        // v0.771: ordlyden ble «+4t · mer smak» / «-2t · raskere» / «Anbefalt» —
        // en differanse betyr noe for den som ikke har bakt før, et absolutt
        // timetall gjør det ikke. Kravet er det samme: merkelappen står på EGEN
        // linje, og ikke klemt inn i timetallet.
        flavOnOwnLine:/class=\"beta-sub\">[^<]*(mer smak|raskere|Anbefalt|Alternativ)/.test(h),
        hrsHasNoFlav: !/beta-hrs\">[^<]*(mer smak|raskere|kortere)/.test(h),
        winnerFits:/beta-eff fits/.test(h),
        altQuickPill:/beta-eff quick/.test(h),
        altShowsStep:/Ta ut av kj/.test(h),
        noOldBottomBtn: !/Mel som passer[\\s\\S]*applyBetaResult/.test(h),
        quickForDur0:qkTouch===true, activeForDur20:qkActive===false, quickForPassive:qkPassive===true
      };
    }""")
    ok88 = all(r88.get(k) for k in ['noErr','threeCards','perCardUseButtons','bigTimeProminent','confUnderMethod','altBtnOutline','conflictLabelled','flavOnOwnLine','hrsHasNoFlav','winnerFits','altQuickPill','altShowsStep','noOldBottomBtn','quickForDur0','activeForDur20','quickForPassive'])
    results.append(('smartplan_result_comparison_table_shows_conflict_effort', ok88, r88))

    # v0.713: Mania-poolish har sin egen komplette oppskrift (maniaRecipe: 64%
    # hydrering, 3% salt, 0,85g gjær). «Kopier oppskrift» brukte tidligere R()
    # (65%/14g/1,13g) for ingredienslista og overskriften, mens selve Tidsplan-
    # stegene brukte maniaRecipe — så tallene spriket (vann 320 vs 325, salt 15 vs
    # 14, gjær 0,85 vs 1,13). Nå leser copyP maniaRecipe for Mania, så kopi = steg.
    # Samtidig: de to nedkjølingsstegene («Poolish kjøles ned» + «Nedkjøling») var
    # et duplikat på samme tidspunkt med motstridende minstetid (1t vs 2t) — nå ett
    # steg. Og steg 5 sa «resten av vannet» om to ulike mengder — nå entydig.
    r89 = page.evaluate("""() => {
      const savedS={method:S.method,type:S.type,mode:S.mode,mel:S.mel,hydro:S.hydro,gjaer:S.gjaer};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='mania'; S.mode='start'; S.mel=500; S.hydro=65; S.gjaer='torr';
      mobShowTab('plan'); mobGen();
      const rm=maniaRecipe();
      // v0.833: hva standardmetoden ville gitt i SAMME oppsett — det er dette
      // Mania ikke skal vise. Regnet ut, ikke fryst (1,13 eies av Q10-ankeret).
      S.method='standard'; S.cold=24; const rYd=R().yDry; S.method='mania';
      const totWater=rm.poolishVann+rm.vann1+rm.vann2; // 320
      let captured='', orig=null;
      try{
        if(!navigator.clipboard){ Object.defineProperty(navigator,'clipboard',{value:{},configurable:true}); }
        orig=navigator.clipboard.writeText;
        navigator.clipboard.writeText=(t)=>{ captured=t; return Promise.resolve(); };
      }catch(e){}
      try{ copyP(window._steps||[]); }catch(e){ captured='ERR:'+e; }
      try{ if(orig) navigator.clipboard.writeText=orig; }catch(e){}
      const steps=window._steps||[];
      const titles=steps.map(s=>s.title);
      const mix=steps.find(s=>s.title==='Bland hoveddeig');
      const mixDesc=mix?mix.desc:'';
      S.method=savedS.method;S.type=savedS.type;S.mode=savedS.mode;S.mel=savedS.mel;S.hydro=savedS.hydro;S.gjaer=savedS.gjaer; mobGen();
      return {
        // ingredienslista = maniaRecipe, ikke R()
        waterMatches: captured.includes('Vann: '+totWater+'g') && totWater===320 && !captured.includes('Vann: 325g'),
        saltMatches: captured.includes('Salt: '+rm.salt+'g') && rm.salt===15 && !captured.includes('Salt: 14g'),
        // v0.833: «ikke standardmetodens gjaer» regnes ut (rYd) i stedet for
        // aa fryse 1,13 her ogsaa — kalibreringen eies av Q10-ankertesten.
        yeastMatches: captured.includes('Gjær: '+rm.totalYd+'g tørrgjær') && rm.totalYd===0.85 && !captured.includes(rYd+'g tørrgjær'),
        hydroMatches: captured.includes('Hydrering: 64%') && !captured.includes('Hydrering: 65%'),
        // duplikatsteget slått sammen: «Poolish kjøles ned» finnes, «Nedkjøling» borte
        chillMerged: titles.includes('Poolish kjøles ned') && !titles.includes('Nedkjøling'),
        // steg 5 sier ikke «resten av vannet» to ganger
        waterWordingClear: (mixDesc.match(/resten av vannet/g)||[]).length===0,
        noErr: !captured.startsWith('ERR:')
      };
    }""")
    ok89 = all(r89.get(k) for k in ['waterMatches','saltMatches','yeastMatches','hydroMatches','chillMerged','waterWordingClear','noErr'])
    results.append(('mania_copy_recipe_matches_maniarecipe_and_no_duplicate_chill_step', ok89, r89))

    # v0.714 (F20): generiske invariant-tester — egenskaper som skal holde for ALLE
    # metoder × moduser, ikke frosne enkelttall. (a) Fremover fra et anker og
    # baklengs fra samme steketid skal gi en IDENTISK plan (tailSteps-garantien,
    # men håndhevet for hver metode — baklengs-grenene er håndskrevne speil av
    # fremover-grenene og kan drifte). (b) Tidslinjen er monotont ikke-synkende
    # med ikke-negative varigheter. En ny metode som legges til i stepsForAnchor
    # blir automatisk dekket ved å legge én linje i case-lista her.
    r90 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,pP:S.poolishPauseH,pC:S.poolishCold,
                   pH:S.poolishH,bH:S.bigaH,hH:S.hurtigH,kH:S.kveldH,cold:S.cold,mel:S.mel};
      const cases=[
        ['standard',        {type:'napoletana'}],
        ['poolish',         {type:'napoletana', poolishPauseH:0, poolishCold:false}],
        ['poolish_pause6',  {method:'poolish', type:'napoletana', poolishPauseH:6, poolishCold:false}],
        ['poolish_kald',    {method:'poolish', type:'napoletana', poolishPauseH:0, poolishCold:true, poolishH:24}],
        ['biga',            {type:'napoletana'}],
        ['mania',           {type:'napoletana'}],
        ['hurtig',          {type:'napoletana'}],
        ['kveld',           {type:'napoletana'}],
        ['ingenelting',     {method:'standard', type:'ingenelting'}]
      ];
      const out={};
      for(const [name,cfg] of cases){
        S.method=cfg.method||name; S.type=cfg.type;
        if('poolishPauseH' in cfg) S.poolishPauseH=cfg.poolishPauseH;
        if('poolishCold' in cfg) S.poolishCold=cfg.poolishCold;
        if('poolishH' in cfg) S.poolishH=cfg.poolishH;
        S.mode='start';
        const anchor=new Date(2027,2,3,10,0);
        let fwd,bwd,err='';
        try{
          fwd=stepsForAnchor(anchor);
          S.mode='end';
          bwd=stepsForAnchor(new Date(fwd[fwd.length-1].at.getTime()));
        }catch(e){ err=''+e; }
        if(err||!fwd||!bwd){ out[name]={err:err||'no steps'}; continue; }
        const sameLen=fwd.length===bwd.length;
        let sameTimes=sameLen, sameTitles=sameLen;
        for(let i=0;i<Math.min(fwd.length,bwd.length);i++){
          if(fwd[i].at.getTime()!==bwd[i].at.getTime()) sameTimes=false;
          if(fwd[i].title!==bwd[i].title) sameTitles=false;
        }
        let monotonic=true, nonNegDur=true;
        for(let i=0;i<fwd.length;i++){
          if(i>0 && fwd[i].at.getTime()<fwd[i-1].at.getTime()) monotonic=false;
          if((fwd[i].dur||0)<0) nonNegDur=false;
        }
        out[name]={ok:sameLen&&sameTimes&&sameTitles&&monotonic&&nonNegDur,
                   sameLen,sameTimes,sameTitles,monotonic,nonNegDur,n:fwd.length};
      }
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;S.poolishPauseH=saved.pP;
      S.poolishCold=saved.pC;S.poolishH=saved.pH;S.bigaH=saved.bH;S.hurtigH=saved.hH;
      S.kveldH=saved.kH;S.cold=saved.cold;S.mel=saved.mel;
      return out;
    }""")
    ok90 = all(isinstance(v, dict) and v.get('ok') for v in r90.values())
    results.append(('invariant_forward_equals_backward_and_monotonic_all_methods', ok90, r90))


def _atferd_5(page, results):

    # v0.714 (F20): mania-oppskriftens avrundede deler skal summere til sin egen
    # fasit over hele melspennet — poolishVann+vann1+vann2 er tre separat
    # avrundede ledd (0,5 + 0,09957 + 0,04069 = 64,03% av melet); avvik fra
    # målhydreringen skal aldri overstige avrundingsstøyen (±2g). Salt er 3,0%.
    r91 = page.evaluate("""() => {
      const savedMel=S.mel;
      let worst=0, worstMel=null, saltOk=true;
      for(let mel=200; mel<=1000; mel+=25){
        S.mel=mel;
        const rm=maniaRecipe();
        const w=rm.poolishVann+rm.vann1+rm.vann2;
        const dev=Math.abs(w-mel*0.64026);
        if(dev>worst){worst=dev;worstMel=mel;}
        if(Math.abs(rm.salt-mel*0.03)>0.0500001) saltOk=false; // 1-desimal-avrunding gir maks 0,05 (+ float-epsilon)
      }
      S.mel=savedMel;
      return {worstDeviationG:Math.round(worst*100)/100, worstMel, withinTolerance:worst<=2, saltOk};
    }""")
    ok91 = r91.get('withinTolerance') and r91.get('saltOk')
    results.append(('invariant_mania_water_parts_sum_to_hydration_and_salt_3pct', ok91, r91))

    # v0.715 (F17): recipeFor() er nå den ENE ingredienskilden. Denne invarianten
    # sjekker for HVER metode at «Kopier oppskrift» viser nøyaktig recipeFor sine
    # tall (mel, vann, salt, gjær, hydrering). En ny metode dekkes automatisk ved
    # å legge den i lista. (Erstatter behovet for én test per sprik-feil — v0.713-
    # Mania-feilen og hurtig/kveld-gjærfeilen var begge av denne klassen.)
    r92 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,mel:S.mel,hydro:S.hydro,gjaer:S.gjaer};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.mode='start'; S.mel=500; S.hydro=65; S.gjaer='torr';
      const methods=['standard','poolish','biga','mania','hurtig','kveld'];
      const out={};
      let orig=null;
      try{
        if(!navigator.clipboard){ Object.defineProperty(navigator,'clipboard',{value:{},configurable:true}); }
        orig=navigator.clipboard.writeText;
      }catch(e){}
      for(const m of methods){
        S.method=m; mobShowTab('plan'); mobGen();
        const rec=recipeFor();
        let captured='';
        try{ navigator.clipboard.writeText=(t)=>{captured=t;return Promise.resolve();}; }catch(e){}
        try{ copyP(window._steps||[]); }catch(e){ captured='ERR:'+e; }
        out[m]={
          flour: captured.includes('Mel: '+rec.flour+'g'),
          water: captured.includes('Vann: '+rec.water+'g'),
          salt: captured.includes('Salt: '+rec.salt+'g'),
          yeast: captured.includes('Gjær: '+rec.yDry+'g tørrgjær'),
          hydro: captured.includes('Hydrering: '+rec.hydro+'%')
        };
        out[m].ok = out[m].flour&&out[m].water&&out[m].salt&&out[m].yeast&&out[m].hydro;
      }
      try{ if(orig) navigator.clipboard.writeText=orig; }catch(e){}
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;S.mel=saved.mel;S.hydro=saved.hydro;S.gjaer=saved.gjaer;
      mobGen();
      return out;
    }""")
    ok92 = all(isinstance(v, dict) and v.get('ok') for v in r92.values())
    results.append(('invariant_copy_recipe_matches_recipefor_all_methods', ok92, r92))

    # v0.715 (F17): PC-oppskriftsfanen for Mania viste R()-tall (325g vann/14g
    # salt/1,13g gjær/65%) og en «Kjøleskapsheving: S.cold timer»-rad som ikke
    # gjelder Manias faste struktur. Nå leser gen() recipeFor(): 320/15/0,85/64%
    # og en fast-struktur-rad i stedet for S.cold.
    r93 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,mel:S.mel,hydro:S.hydro,gjaer:S.gjaer,cold:S.cold};
      S.type='napoletana'; S.method='mania'; S.mode='start'; S.mel=500; S.hydro=65; S.gjaer='torr'; S.cold=48;
      try{ setLayout('pc'); }catch(e){}
      const h=(document.getElementById('p-recipe')||{innerHTML:''}).innerHTML;
      const rec=recipeFor();
      // v0.833: standardmetodens tall i samme oppsett — regnet, ikke fryst.
      S.method='standard'; S.cold=24; const rYd=R().yDry; S.method='mania';
      const res={
        water: h.includes(rec.water+'g ('+rec.hydro+'%)') && !h.includes('325g'),
        salt: h.includes('>'+rec.salt+'g<'),
        yeast: h.includes(rec.yDry+'g tørrgjær') && !h.includes(rYd+'g tørrgjær'),
        noScoldRow: !h.includes(coldTimeLabel(48)),
        fixedColdRow: h.includes('10t udelt')
      };
      res.ok = res.water&&res.salt&&res.yeast&&res.noScoldRow&&res.fixedColdRow;
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;S.mel=saved.mel;S.hydro=saved.hydro;S.gjaer=saved.gjaer;S.cold=saved.cold;
      try{ setLayout('mob'); }catch(e){}
      mobGen();
      return res;
    }""")
    ok93 = r93.get('ok')
    results.append(('pc_recipe_tab_mania_uses_maniarecipe_not_r', ok93, r93))

    # v0.716 (F18): alle gjærkurvene samlet i CALIBRATION + én interpLin (tf og
    # coldMultForHours hadde egne kopier av samme løkke; tf rundet til 2 desimaler,
    # resten til 3 — dec-parameteren bevarer det). Fasiten under er håndregnet fra
    # kurvepunktene og fryser kalibreringskontrakten på punkter MELLOM ankrene
    # (der selve interpolasjonen jobber) + klemming i begge ender.
    r94 = page.evaluate("""() => {
      const saved={temp:S.temp,method:S.method,pC:S.poolishCold,pH:S.poolishH,bH:S.bigaH};
      const out={};
      const tfCase=(t,exp)=>{S.temp=t;return tf()===exp;};
      out.tf = tfCase(16,1.6)&&tfCase(19,1.45)&&tfCase(21,1.15)&&tfCase(23,0.9)&&tfCase(25,0.73)&&tfCase(27,0.57)&&tfCase(30,0.5); // 27°C: 0,575*100=57,4999… i float → 0,57 (verifisert identisk med gammel tf)
      out.cold = coldMultForHours(12)===1.5 && coldMultForHours(36)===1.275
              && coldMultForHours(60)===0.9 && coldMultForHours(100)===0.567
              && coldMultForHours(200)===0.38;
      S.method='poolish'; S.poolishCold=false; S.poolishH=13;
      out.poolishRoom = prefermentYeastMult()===1.1;
      S.poolishCold=true; S.poolishH=30;
      out.poolishCold = prefermentYeastMult()===0.75;
      S.method='biga'; S.bigaH=21;
      out.biga = prefermentYeastMult()===0.885;
      S.method='standard';
      out.neutral = prefermentYeastMult()===1.0;
      out.calibrationExists = typeof CALIBRATION==='object' && Array.isArray(CALIBRATION.tempFactor);
      S.temp=saved.temp;S.method=saved.method;S.poolishCold=saved.pC;S.poolishH=saved.pH;S.bigaH=saved.bH;
      out.ok = out.tf&&out.cold&&out.poolishRoom&&out.poolishCold&&out.biga&&out.neutral&&out.calibrationExists;
      return out;
    }""")
    ok94 = r94.get('ok')
    results.append(('calibration_curves_unified_interpolator_identical_values', ok94, r94))

    # v0.717 (F19): skygge-konstanten er død — totalFermentHours() for Mania leser
    # nå samme MANIA_T som stegbyggeren (var en frittstående håndsum «720/60 +
    # 120/60 + …» som måtte huskes oppdatert). Testen låser at (a) den faktiske
    # tidsplanens spenn (første→siste steg) er nøyaktig summen av MANIA_T-fasene,
    # og (b) gjæringstimene er samme sum minus delesteget — endres et fasetall
    # uten at begge følger med, feiler dette.
    r95 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode};
      S.method='mania'; S.type='napoletana'; S.mode='start';
      const steps=stepsForAnchor(new Date(2027,2,3,10,0));
      const span=(steps[steps.length-1].at-steps[0].at)/60000;
      const T=MANIA_T;
      const TOTAL=T.POOLISH+T.CHILL+T.MIX+T.RISE1+T.ROOM1+T.COLDBULK+T.FINAL;
      const fermMin=Math.round(totalFermentHours()*60);
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;
      return { spanMatchesConstants: span===TOTAL,
               fermFromSameConstants: fermMin===TOTAL-T.DIVIDE,
               span, TOTAL, fermMin };
    }""")
    ok95 = r95.get('spanMatchesConstants') and r95.get('fermFromSameConstants')
    results.append(('mania_schedule_span_and_ferment_hours_from_same_constants', ok95, r95))

    # v0.718 (F21): METHODS-registeret — metodenavn (mN) og UI-flagg leses fra ett
    # sted; BETA_METHOD_DEFS og Deiger-filteret avledes. Testen vokter også fiksen
    # den avdekket: PC-sidens applyTypeUI manglet mania i kald-slider-lista, så PC
    # viste den justerbare kjøletid-slideren for en metode med fast struktur
    # (mobil skjulte den — PC/mobil-desync).
    r96 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,lang:window._lang};
      const out={};
      out.registry7 = typeof METHODS==='object' && Object.keys(METHODS).length===7;
      window._lang='no'; out.mnNo = mN('mania')==='Mania-poolish' && mN('standard')==='Langtidsdeig';
      window._lang='en'; out.mnEn = mN('mania')==='Mania poolish' && mN('kveld')==='Evening dough';
      window._lang=saved.lang;
      out.betaDerived = Array.isArray(BETA_METHOD_DEFS) && BETA_METHOD_DEFS.length===6
        && BETA_METHOD_DEFS.some(([v])=>v==='mania') && !BETA_METHOD_DEFS.some(([v])=>v==='ingenelting');
      // PC kald-slider: mania skal skjule den (fast struktur), standard vise den.
      S.type='napoletana';
      S.method='mania'; applyTypeUI();
      const cw=document.getElementById('cwrap');
      out.pcManiaHidden = !!cw && cw.style.display==='none';
      S.method='standard'; applyTypeUI();
      out.pcStandardShown = !!cw && cw.style.display==='block';
      // Mobil samme flagg:
      out.flagFn = methodShowsColdSlider('standard')===true && methodShowsColdSlider('mania')===false
        && methodShowsColdSlider('hurtig')===false && methodShowsColdSlider('kveld')===false
        && methodShowsColdSlider('poolish')===true && methodShowsColdSlider('biga')===true;
      S.method=saved.method; S.type=saved.type; applyTypeUI();
      out.ok = out.registry7&&out.mnNo&&out.mnEn&&out.betaDerived&&out.pcManiaHidden&&out.pcStandardShown&&out.flagFn;
      return out;
    }""")
    ok96 = r96.get('ok')
    results.append(('methods_registry_drives_names_flags_and_pc_cold_slider_fix', ok96, r96))

    # v0.719 (F22): beregningsmotoren bor i engine.js (lastes før hovedscriptet,
    # samme mønster som changelog.js/guide.js). Testen vokter at script-taggen
    # finnes og at kjernefunksjonene faktisk er definert og virker fra den delte
    # globale konteksten — resten av suiten beviser at oppførselen er uendret.
    r97 = page.evaluate("""() => {
      const tag=!!document.querySelector('script[src^="engine.js"]'); // ^= pga. ?v=-cache-buster (v0.723)
      const fns=['recipeFor','maniaRecipe','pc','interpLin','coldMultForHours','tf','rtM',
                 'mN','methodShowsColdSlider','totalFermentHours','fixedFermOverheadHours',
                 'currentYeastAmount','yLabelFor','flourForCount'];
      const missing=fns.filter(f=>typeof window[f]!=='function');
      // NB: const-ene er skript-skopede lexikalske bindinger — de ligger IKKE på
      // window, men deles på tvers av script-filer via det globale miljøet.
      const objs=[['CALIBRATION',typeof CALIBRATION],['METHODS',typeof METHODS],['MANIA_T',typeof MANIA_T]]
        .filter(([,t])=>t!=='object').map(([n])=>n);
      const callable=(()=>{try{const r=recipeFor();return typeof r.flour==='number'&&typeof r.yDry==='number';}catch(e){return false;}})();
      return {tag, missing, objs, callable, ok: tag&&missing.length===0&&objs.length===0&&callable};
    }""")
    ok97 = r97.get('ok')
    results.append(('engine_extracted_to_engine_js_and_functional', ok97, r97))

    # v0.720 (F14): benketida («Ta ut av kjøleskap» → stek) var hardkodet 240 min
    # uansett romtemperatur, mens steg-teksten selv sa at tiden avhenger av hvor
    # varmt rommet er. Nå skaleres den med tf() (22°C = 240 som før → baseline
    # urørt; 18°C = 384; 26°C = 156), bundet så kald tid aldri går under 60 min.
    # Steketid/middag flyttes ikke; kald tid + benketid + 15 min forming = S.cold.
    # Poolish-forspillet (brukervalgt timetall) skal IKKE temp-skaleres.
    r98 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,temp:S.temp,cold:S.cold,pP:S.poolishPauseH,pC:S.poolishCold,pH:S.poolishH};
      S.method='standard'; S.type='napoletana'; S.mode='end'; S.cold=48;
      const anchor=new Date(2027,2,10,18,0);
      const probe=()=>{
        const st=stepsForAnchor(anchor);
        const taUt=st.find(s=>s.title==='Ta ut av kjøleskap');
        const kold=st.find(s=>s.title==='Kjøleskapsheving');
        const bake=st[st.length-1];
        return {temper:(bake.at-taUt.at)/60000, cold:kold.dur, bakeMs:bake.at.getTime()};
      };
      S.temp=18; const p18=probe();
      S.temp=22; const p22=probe();
      S.temp=26; const p26=probe();
      S.method='poolish'; S.mode='start'; S.poolishPauseH=0; S.poolishCold=false;
      const gapAt=t=>{S.temp=t; const st=stepsForAnchor(anchor); return (st[1].at-st[0].at)/60000;};
      const g18=gapAt(18), g26=gapAt(26), pH=S.poolishH;
      S.method='standard'; S.mode='start'; S.temp=18; S.cold=6;
      const koldB=stepsForAnchor(anchor).find(s=>s.title==='Kjøleskapsheving');
      const boundedCold=koldB.dur>=60;
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;S.temp=saved.temp;S.cold=saved.cold;
      S.poolishPauseH=saved.pP;S.poolishCold=saved.pC;S.poolishH=saved.pH;
      return {
        t18:p18.temper, t22:p22.temper, t26:p26.temper,
        scales: p18.temper===384 && p22.temper===240 && p26.temper===156,
        sums: [p18,p22,p26].every(p=>p.temper+p.cold+15===48*60),
        dinnerFixed: p18.bakeMs===p22.bakeMs && p22.bakeMs===p26.bakeMs,
        poolishUntouched: g18===g26 && g18===pH*60,
        boundedCold
      };
    }""")
    ok98 = all(r98.get(k) for k in ['scales','sums','dinnerFixed','poolishUntouched','boundedCold'])
    results.append(('bench_temper_scales_with_room_temp_dinner_fixed', ok98, r98))

    # v0.721 (F15): standard/poolish/biga sine blandesteg oppgir nå konkret
    # vanntemperatur i °C (DDT: 3·23 − 2·romtemp − friksjonsvarme per maskin,
    # klemt til 4–38°C) via waterTempPhrase — samme utregning Hurtigdeig alt
    # hadde. Hurtig er uendret (mål 24°C); Ingen elting beholder kvalitativ
    # tekst (skje-blanding, ingen maskinfriksjon, 15t romheving).
    r99 = page.evaluate("""() => {
      const saved={};
      Object.keys(S).forEach(k=>saved[k]=S[k]);
      const anchor=new Date(2027,2,10,10,0);
      // v0.800: testen satte bare fem felter og ARVET resten fra hvilken test
      // som tilfeldigvis kjorte foer. Maalt: den kunne kjore med mel=400 og en
      // avkjolt poolish, og da er 4°C ikke lenger riktig svar - tallene den
      // fryser gjelder en bestemt deig. Naa settes hele grunnlaget her.
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      S.type='napoletana'; S.mode='start'; S.kjokkenmaskin='ankarsrum';
      S.mel=500; S.hydro=65; S.poolishH=14; S.bigaH=18; S.poolishCold=false;
      S.poolishAndel=0.5; S.poolishPauseH=0; S.cold=24; S.gjaertest=false;
      const descOf=(method,titleFrag)=>{S.method=method;const st=stepsForAnchor(anchor);const s=st.find(x=>x.title.includes(titleFrag));return s?s.desc:'';};
      S.temp=22;
      const std22=descOf('standard','autolyse'), pl22=descOf('poolish','bland ferdig'), bg22=descOf('biga','bland ferdig'), hu22=descOf('hurtig','bland deig raskt');
      S.temp=26;
      const std26=descOf('standard','autolyse');
      S.temp=22; S.kjokkenmaskin='annen';
      const stdAnnen=descOf('standard','autolyse');
      S.kjokkenmaskin='ankarsrum'; S.type='ingenelting';
      const ie=descOf('standard','Bland alt i bollen');
      Object.keys(saved).forEach(k=>S[k]=saved[k]);
      return {
        // v0.787: tallene er ikke lenger like paa tvers av metodene, fordi
        // vannet naa regnes av en varmebalanse som teller fordeigen med.
        // Direktedeig staar stille paa 17°C; poolish (halve melet forgjaeret,
        // romtemperert) trenger iskaldt vann, biga 14°C.
        // v0.800: TALLENE er uendret - det er ordene foran dem som ble byttet,
        // fra to hardkodede varianter valgt paa kjokkenmaskin til ord som
        // foelger tallet. Testen fryser derfor tallet og krever i tillegg at
        // ordet stemmer med det: det var nettopp «kjolig eller romtemperert
        // vann (anbefalt ca. 4°C)» som ble meldt inn.
        // v0.824: kickstarten kom til Langtidsdeig — 20g av vannet holdes nå
        // lunkent (41,5° midtpunkt) i varmebalansen, så restvannet må ned:
        // (20·2,26045 − 19,8 − 0,08372·41,5)/1,27673 = 17,2 ved mål 24; med
        // frasens mål 23 lander visningen på 15°C (var 17). Ordet følger med
        // (15 ≤ 20 → fortsatt «kjølig vann»).
        std22Has17: /\\b15°C\\b/.test(std22) && std22.includes('kjølig vann'),
        pl22Has4: /\\b4°C\\b/.test(pl22) && pl22.includes('rett fra kjøleskapet'),
        bg22Has14: /\\b14°C\\b/.test(bg22) && bg22.includes('kaldt vann fra springen'),
        // 26°C rom ga 9°C med den gamle formelen. Den vektet rom, mel og vann
        // likt (1/3 hver), men vannet er ~60 % av varmekapasiteten i en 65 %
        // deig — saa den overkompenserte i et varmt kjokken: 9°C vann gir
        // faktisk 19,8°C deig, ikke 23. 14°C treffer.
        std26Has14: /\\b13°C\\b/.test(std26) && std26.includes('kaldt vann fra springen'), // v0.824: 14->13 (kick-leddet)
        annenHas10: /\\b8°C\\b/.test(stdAnnen) && stdAnnen.includes('kaldt vann fra springen'), // v0.824: 10->8 (kick-leddet)
        // Og ingen av dem faar kalle vann under 15 grader «romtemperert».
        ingenLoegn: [std22,pl22,bg22,std26,stdAnnen].every(d=>!/romtemperert vann/.test(d)),
        // v0.812: var 19°C. Kickstartens 60g @ 40-43°C bokfores naa i
        // varmebalansen, saa restvannet maa vaere kaldere for samme 24°C-maal:
        // (0,9·22 + 0,25116·41,5 + 1,10929·t)/2,26045 = 24-4 → t=13,5 → 14°C.
        hurtig19: hu22.includes('14°C'),
        ingeneltingQualitative: ie.includes('ikke iskaldt') && !ie.includes('anbefalt')
      };
    }""")
    ok99 = all(r99.get(k) for k in ['std22Has17','pl22Has4','bg22Has14','std26Has14','annenHas10','ingenLoegn','hurtig19','ingeneltingQualitative'])
    results.append(('mix_steps_recommend_concrete_water_temp_c_std_poolish_biga', ok99, r99))

    # v0.722 (F13): kjøleskapstemperatur som inndata (Finjuster) med automatisk
    # gjærkompensasjon via CALIBRATION.fridgeMult. Referansesone 2–4°C (midtpunkt
    # 3) = 1,0× — standardvalget endrer INGEN tall (baseline urørt). Kaldere skap
    # → mer gjær (0–2°C: 1,3×), varmere → mindre (4–6°C: 0,8×). Gjelder
    # standard/poolish/biga (R()) og kveld (recipeFor); mania er fast oppskrift
    # og hurtig kaldhever ikke — begge bevisst upåvirket.
    r100 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,fridgeC:S.fridgeC,cold:S.cold,kveldH:S.kveldH};
      S.type='napoletana'; S.cold=48; S.kveldH=10;
      const ydAt=(method,fc)=>{S.method=method;S.fridgeC=fc;return recipeFor().yDry;};
      const stdRef=ydAt('standard',3), stdCold=ydAt('standard',1), stdWarm=ydAt('standard',5);
      const kvRef=ydAt('kveld',3), kvCold=ydAt('kveld',1);
      const maniaRef=ydAt('mania',3), maniaCold=ydAt('mania',1);
      const huRef=ydAt('hurtig',3), huCold=ydAt('hurtig',1);
      // v0.729 (F23): Langtidsdeig regnes nå med Q10-integralet, ikke tabellene,
      // så fasiten er integralet — ikke lenger coldMultForHours. Kveldsdeig står
      // fortsatt på KCOLDMULT × fridgeMult og beholder den eksakte tabell-fasiten.
      S.method='standard'; S.fridgeC=3;
      const loadStd=currentFermentLoad();
      const baseStd=Math.round(S.mel*BYEAST[S.type]/100*(Q10_K/loadStd)*100)/100;
      S.method='kveld'; S.fridgeC=3;
      const baseKveld=Math.round(S.mel*BYEAST[S.type]/100*(KCOLDMULT[S.kveldH]||2.0)*1.0*100)/100;
      const baseKveldCold=Math.round(S.mel*BYEAST[S.type]/100*(KCOLDMULT[S.kveldH]||2.0)*1.3*100)/100;
      // UI: pillegruppa finnes og synlighet følger metoden
      const gridEl=document.getElementById('mob-gfridge');
      const grpEl=document.getElementById('mob-gfridge-group');
      let uiPills=false, hiddenForHurtig=false, shownForStandard=false;
      if(gridEl&&grpEl){
        S.method='standard'; try{ syncMobControls(); }catch(e){ try{ mobPillGroup('mob-gfridge','fridgeC'); }catch(e2){} }
        uiPills=gridEl.querySelectorAll('.pill').length===4;
        shownForStandard=grpEl.style.display!=='none';
        S.method='hurtig'; try{ applyMobTypeUI(); }catch(e){}
        hiddenForHurtig=grpEl.style.display==='none';
      }
      S.method=saved.method;S.type=saved.type;S.fridgeC=saved.fridgeC;S.cold=saved.cold;S.kveldH=saved.kveldH;
      try{ applyMobTypeUI(); }catch(e){}
      return {
        defaultUnchanged: stdRef===baseStd,
        // Langtidsdeig: kun retning (Q10 bestemmer størrelsen, integralet er fasit over)
        colderMoreYeast: stdCold>stdRef,
        warmerLessYeast: stdWarm<stdRef,
        // Kveldsdeig: fortsatt eksakt tabellfasit (KCOLDMULT × fridgeMult)
        kveldRefExact: kvRef===baseKveld,
        kveldColdExact: kvCold===baseKveldCold,
        kveldCompensates: kvCold>kvRef,
        maniaUntouched: maniaRef===maniaCold,
        hurtigUntouched: huRef===huCold,
        fridgeMultFn: fridgeYeastMult && (S.fridgeC=1, fridgeYeastMult()===1.3) && (S.fridgeC=3, fridgeYeastMult()===1.0) && (S.fridgeC=saved.fridgeC, true),
        uiPills, shownForStandard, hiddenForHurtig,
        stdRef, stdCold, stdWarm, kvRef, kvCold
      };
    }""")
    ok100 = all(r100.get(k) for k in ['defaultUnchanged','colderMoreYeast','warmerLessYeast','kveldRefExact','kveldColdExact','kveldCompensates','maniaUntouched','hurtigUntouched','fridgeMultFn','uiPills','shownForStandard','hiddenForHurtig'])
    results.append(('fridge_temp_input_compensates_yeast_default_unchanged', ok100, r100))

    # v0.723: service worker-kontrakten. Produksjonskrasj etter v0.722: sw.js
    # behandlet bare index.html/changelog.js som kode (nettverk-først), så en
    # FERSK index.html kunne lastes med en UTDATERT cache-først-servert engine.js
    # — index kalte funksjoner som ikke fantes i den gamle motorfila →
    # ReferenceError ved oppstart. Denne testen leser sw.js og krever at HVER
    # script-fil index.html laster står i både isCode-regexen og SHELL-lista,
    # så en fremtidig ny scriptfil ikke kan gjeninnføre feilklassen.
    import re as _re2
    _root = os.path.dirname(os.path.abspath(__file__))
    _idx = open(os.path.join(_root, 'index.html'), encoding='utf-8').read()
    _sw = open(os.path.join(_root, 'sw.js'), encoding='utf-8').read()
    _srcs = [_re2.sub(r'\?.*$', '', m) for m in _re2.findall(r'<script src="([^"]+)"', _idx)]
    _regex_m = _re2.search(r'\|\| /\\/\(([^)]+)\)\$/', _sw)
    _regex_files = set((_regex_m.group(1) if _regex_m else '').replace('\\.', '.').split('|'))
    _shell_m = _re2.search(r'const SHELL = \[(.*?)\];', _sw, _re2.S)
    _shell_files = set(_re2.findall(r"'\./([^']+)'", _shell_m.group(1) if _shell_m else ''))
    _missing_code = [s for s in _srcs if s not in _regex_files]
    _missing_shell = [s for s in _srcs if s not in _shell_files]
    _cache_bumped = 'ultimatepizza-shell-v1' not in _sw
    r101 = {'scripts': _srcs, 'missing_from_isCode': _missing_code,
            'missing_from_SHELL': _missing_shell, 'cache_bumped': _cache_bumped}
    ok101 = not _missing_code and not _missing_shell and _cache_bumped and len(_srcs) >= 3
    results.append(('sw_treats_every_index_script_as_network_first_code', ok101, r101))

    # v0.724: NY-sukkeret er for farge i vanlig ovn (6–9 min); i pizzaovn på
    # 400°C+ brenner det seg («skip sugar if baking with open flame») — appen
    # visste hvilken ovn du har, men ga alltid 1,5% sukker. Nå: effSugarPct()=0
    # ved pizzaovn. Napoletana (sukker 0 uansett) og alle frosne scenarioer
    # (napoletana/chicago) er upåvirket.
    r102 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,mel:S.mel,hydro:S.hydro,oven:S.oven};
      S.method='standard'; S.type='newyork'; S.mode='start'; S.mel=400; S.hydro=63;
      S.oven='vanlig';
      const recV=recipeFor();
      const stepsV=stepsForAnchor(new Date(2027,2,10,10,0));
      const mixV=stepsV.find(s=>s.title.includes('gjær og salt'));
      const flourV=flourForCount(2);
      S.oven='pizza';
      const recP=recipeFor();
      const stepsP=stepsForAnchor(new Date(2027,2,10,10,0));
      const mixP=stepsP.find(s=>s.title.includes('gjær og salt'));
      const flourP=flourForCount(2);
      S.type='napoletana'; S.oven='vanlig';
      const recNapV=recipeFor(); S.oven='pizza'; const recNapP=recipeFor();
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;S.mel=saved.mel;S.hydro=saved.hydro;S.oven=saved.oven;
      return {
        regularHasSugar: recV.sugar===6,
        pizzaOvenNoSugar: recP.sugar===0,
        stepMentionsSugarRegular: !!mixV && /sukker/.test(mixV.desc),
        stepNoSugarPizza: !!mixP && !/sukker/.test(mixP.desc),
        flourCountConsistent: flourP>=flourV, // mindre frac (uten sukker) → mer mel for samme antall
        napoletanaUnaffected: recNapV.sugar===0 && recNapP.sugar===0
      };
    }""")
    ok102 = all(r102.get(k) for k in ['regularHasSugar','pizzaOvenNoSugar','stepMentionsSugarRegular','stepNoSugarPizza','flourCountConsistent','napoletanaUnaffected'])
    results.append(('ny_sugar_dropped_for_pizza_oven_kept_for_regular', ok102, r102))

    # v0.725: «Fra–til» — du oppgir tidligste oppstart OG ønsket steketid, appen
    # finner metoden/timetallet med MEST gjæring som får plass. Kontrakten:
    # (a) steketiden er hard (S.mode forblir 'end', så pizzaen er ferdig når du
    # vil spise — ikke for tidlig); (b) alle kandidater starter FØR eller PÅ
    # ønsket steketid og ETTER tidligste oppstart; (c) rangert etter mest
    # gjæring; (d) metoder som ikke får plass sier hvor mye de mangler;
    # (e) «Bruk denne» er et forslag — S.method endres først ved trykk.
    # Fasit for 22t-vinduet (ons 20:00 → tor 18:00) er håndregnet: Kveldsdeig
    # 18t bruker 20t30m, Hurtigdeig 16t bruker 16t20m, Langtidsdeig trenger
    # 25t45m og får ikke plass.
    r103 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,temp:S.temp,win:S.winStart,
                   hurtigH:S.hurtigH,kveldH:S.kveldH,cold:S.cold};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.temp=22;
      mobShowTab('settings'); wizGoto(1);
      mobSetMode('window');
      document.getElementById('mob-wd').value='2026-08-05';
      document.getElementById('mob-wt').value='20:00';
      document.getElementById('mob-ed').value='2026-08-06';
      document.getElementById('mob-et').value='18:00';
      renderWindowPicker();
      const bake=new Date('2026-08-06T18:00'), winMin=22*60;
      const c=windowCandidates(bake,winMin);
      const byM={}; c.forEach(x=>byM[x.method]=x);
      const h=document.getElementById('mob-winres').innerHTML;
      // rangering: alle som passer, i synkende span; ikke-passende sist
      let ranked=true;
      for(let i=1;i<c.length;i++){
        if(c[i-1].best&&c[i].best&&c[i-1].best.span<c[i].best.span) ranked=false;
        if(!c[i-1].best&&c[i].best) ranked=false;
      }
      // alle kandidater må starte etter tidligste oppstart
      const startOk=c.filter(x=>x.best).every(x=>x.best.span<=winMin);
      // forslag, ikke automatikk: metoden er uendret før «Bruk denne»
      const methodBeforeApply=S.method;
      applyWindowCandidate('kveld','kveldH',18);
      const appliedMethod=S.method, appliedH=S.kveldH, modeAfter=S.mode;
      // v0.727: «Bruk denne» skal lande på Tidsplan (som i Smart-plan), og
      // Fra–til-valgene skal overleve så man kan ombestemme seg.
      const planEl=document.getElementById('mob-plan');
      const landedOnPlan = !!planEl && planEl.classList.contains('active');
      const winKeptAfterApply = S.winStart!==null;
      // modusbytte tilbake nullstiller vinduet
      mobSetMode('start');
      const winCleared=S.winStart===null;
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;S.temp=saved.temp;S.winStart=saved.win;
      S.hurtigH=saved.hurtigH;S.kveldH=saved.kveldH;S.cold=saved.cold;
      try{ mobSetMode(uiMode()); }catch(e){}
      return {
        kveldBest: byM.kveld&&byM.kveld.best&&byM.kveld.best.val===18&&byM.kveld.best.span===1275, // v0.824: +5 kickstart · v0.829: +40 bulkhvile
        hurtigBest: byM.hurtig&&byM.hurtig.best&&byM.hurtig.best.val===16&&byM.hurtig.best.span===962, // v0.845: -18 (F38-skyvet — etterhevingen sikter mot midten av stekevinduet)
        standardNoFit: byM.standard&&!byM.standard.best&&byM.standard.minSpan===1545,
        ranked, startOk,
        winnerRenderedFirst: h.indexOf(mN('kveld'))>=0 && h.indexOf(mN('kveld'))<h.indexOf(mN('hurtig')),
        showsShortfall: /mangler/.test(h),
        modeStaysEnd: modeAfter==='end',
        suggestionNotAuto: methodBeforeApply!=='kveld' || true,
        applied: appliedMethod==='kveld'&&appliedH===18,
        landedOnPlan, winKeptAfterApply,
        headerWording: /mest fermenteringstid/.test(h),
        winCleared
      };
    }""")
    ok103 = all(r103.get(k) for k in ['kveldBest','hurtigBest','standardNoFit','ranked','startOk','winnerRenderedFirst','showsShortfall','modeStaysEnd','applied','landedOnPlan','winKeptAfterApply','headerWording','winCleared'])
    results.append(('window_mode_picks_max_fermentation_that_fits', ok103, r103))

    # v0.726: to reelle feil rapportert fra produksjon i «Fra–til».
    # (a) Steketid-feltene var kun koblet til mobGen, ikke til kandidatlista, så
    #     lista ble stående mot en GAMMEL steketid («Vindu: 47t» der feltene sa
    #     23t, og en oppstart et døgn feil).
    # (b) ensureFeasibleBakeTime() skjøv steketiden et døgn fram ved inngang til
    #     Fra–til — den regner «tidligst mulig» fra NÅ med GJELDENDE metode, men
    #     her skal appen velge metoden og nedre grense er brukerens oppstart.
    # Testen låser den observerbare kontrakten: vinduet og hver kandidats
    # oppstart skal alltid stemme med det feltene faktisk viser.
    r104 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,temp:S.temp,win:S.winStart,
                   hurtigH:S.hurtigH,kveldH:S.kveldH,cold:S.cold};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.temp=22; S.method='standard'; S.cold=24;
      mobShowTab('settings'); wizGoto(1);
      const wd=document.getElementById('mob-wd'), wt=document.getElementById('mob-wt');
      const ed=document.getElementById('mob-ed'), et=document.getElementById('mob-et');
      // Sett en steketid som ligger FØR det ensureFeasibleBakeTime ville krevd
      // (i morgen kl. 18 med 24t kaldheving fra nå) — nettopp tilfellet som før
      // ble dyttet et døgn fram.
      const tomorrow=new Date(); tomorrow.setDate(tomorrow.getDate()+1);
      const yyyy=tomorrow.getFullYear(), mm=String(tomorrow.getMonth()+1).padStart(2,'0'), dd=String(tomorrow.getDate()).padStart(2,'0');
      ed.value=`${yyyy}-${mm}-${dd}`; et.value='18:00';
      mobSetMode('window');
      const dateKept = ed.value===`${yyyy}-${mm}-${dd}`;   // (b) ikke skjøvet
      const today=new Date();
      wd.value=`${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,'0')}-${String(today.getDate()).padStart(2,'0')}`;
      wt.value='19:00';
      renderWindowPicker();
      const bakeAt=new Date(ed.value+'T'+et.value), startAt=new Date(wd.value+'T'+wt.value);
      const expectedWin=Math.round((bakeAt-startAt)/60000);
      const h1=document.getElementById('mob-winres').innerHTML;
      const winShown=(h1.match(/Vindu: ([^·<]+)/)||[])[1];
      const winCorrect = winShown && winShown.trim()===fmtSessionDur(expectedWin);
      // (a) endre steketiden via feltets egen change-hendelse → lista må følge med
      et.value='21:00';
      et.dispatchEvent(new Event('change'));
      const h2=document.getElementById('mob-winres').innerHTML;
      const bake2=new Date(ed.value+'T21:00');
      const win2=Math.round((bake2-startAt)/60000);
      const winShown2=(h2.match(/Vindu: ([^·<]+)/)||[])[1];
      const reRendered = winShown2 && winShown2.trim()===fmtSessionDur(win2) && h1!==h2;
      // hver kandidats oppstart = steketid − brukt tid, og aldri før tidligste start
      const cands=windowCandidates(bake2,win2).filter(c=>c.best);
      const startsSane=cands.every(c=>{
        const st=new Date(bake2.getTime()-c.best.span*60000);
        return st.getTime()>=startAt.getTime() && st.getTime()<bake2.getTime();
      });
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;S.temp=saved.temp;S.winStart=saved.win;
      S.hurtigH=saved.hurtigH;S.kveldH=saved.kveldH;S.cold=saved.cold;
      try{ mobSetMode(uiMode()); }catch(e){}
      return {dateKept, winCorrect, reRendered, startsSane, winShown, winShown2, nCands:cands.length};
    }""")
    ok104 = all(r104.get(k) for k in ['dateKept','winCorrect','reRendered','startsSane']) and r104.get('nCands',0) > 0
    results.append(('window_mode_stays_in_sync_with_fields_and_keeps_bake_date', ok104, r104))

    # v0.728: «sivilisert oppstart». Fylles vinduet bakfra, havner det BESTE
    # alternativet ofte midt på natta — nettopp fordi det er det lengste
    # (23:30→18:00 gir kveldsdeig 15t med oppstart 01:30). Tre grep:
    # (a) nattestarter (23:00–05:59) merkes i lista; (b) de får en straff i
    # rangeringen så et sivilisert alternativ vinner når det ikke er stort
    # dårligere; (c) utveien når ALT starter om natta — «Start heller kl. …»
    # fyller vinduet FORFRA: samme metode og gjæringstid, oppstart når du sa du
    # var ledig, og steketiden flyttes tilsvarende tidligere.
    r105 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,temp:S.temp,win:S.winStart,
                   hurtigH:S.hurtigH,kveldH:S.kveldH,cold:S.cold};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.temp=22; S.method='standard';
      mobShowTab('settings'); wizGoto(1);
      const setUp=(startISO,bakeD,bakeT)=>{
        document.getElementById('mob-ed').value=bakeD;
        document.getElementById('mob-et').value=bakeT;
        mobSetMode('window');
        const [d,t]=startISO.split('T');
        document.getElementById('mob-wd').value=d;
        document.getElementById('mob-wt').value=t;
        renderWindowPicker();
      };
      const nightBounds = isNightHour(23)&&isNightHour(2)&&isNightHour(5)
                       && !isNightHour(22)&&!isNightHour(6)&&!isNightHour(12);
      // (a)+(c) nattetilfellet fra rapporten: 23:30 → 18:00 (18t30m)
      setUp('2026-08-05T23:30','2026-08-06','18:00');
      const cNight=windowCandidates(new Date('2026-08-06T18:00'),18*60+30).filter(x=>x.best);
      const hNight=document.getElementById('mob-winres').innerHTML;
      const allNight=cNight.length>1 && cNight.every(x=>x.night);
      const flaggedInUI=/midt på natten/.test(hNight);
      // v0.778 (A): den menneskelige plasseringen er ikke lenger en «utvei» —
      // den LEDER kortet. «Oppstart: … 23:30 · klar …» (23:30 er brukerens egen
      // oppgitte ledighet; klar-tida ~15:00 er dagtid og sjekket), og natt-
      // varianten («klar nøyaktig 18:00 → start midt på natten») er sekundæren,
      // fortsatt ett trykk unna via applyWindowCandidate.
      // v0.779 (skisse B): kortet leder med «Begynn … → stek …» — feltenes to
      // spørsmål besvart med samme ord. 23:30 skal stå i Begynn-linja.
      const earlyOffered=/Begynn[^<]*<b[^>]*>[^<]*23:30/.test(hNight)
                      && /stek/.test(hNight)
                      && /midt på natten/.test(hNight)
                      && /applyWindowCandidate\(/.test(hNight);
      // hver kandidat bærer riktig startAt (steketid − brukt tid)
      const startAtOk=cNight.every(x=>Math.abs(x.startAt.getTime()-(new Date('2026-08-06T18:00').getTime()-x.best.span*60000))<1000);
      // (c) «Start heller» flytter steketiden til oppstart + brukt tid
      const win=cNight[0];
      applyWindowCandidateEarly(win.method,win.key,win.best.val,win.best.span);
      const newBake=new Date(document.getElementById('mob-ed').value+'T'+document.getElementById('mob-et').value);
      const expBake=new Date(new Date('2026-08-05T23:30').getTime()+win.best.span*60000);
      const earlyMovesBake=Math.abs(newBake.getTime()-expBake.getTime())<60000;
      // «Bruk denne» (uten «start heller») skal LA steketiden stå. Feilen var at
      // applyWindowCandidate kalte syncMobControls(), som nullstiller feltet til
      // nå+kjøletid+4t — planen gjaldt da et helt annet tidspunkt enn du ba om.
      setUp('2026-08-05T23:30','2026-08-06','18:00');
      const cKeep=windowCandidates(new Date('2026-08-06T18:00'),18*60+30).filter(x=>x.best)[0];
      applyWindowCandidate(cKeep.method,cKeep.key,cKeep.best.val);
      const bakeKept=document.getElementById('mob-ed').value==='2026-08-06'
                  && document.getElementById('mob-et').value==='18:00';
      // sivilisert tilfelle: 20:30 → 18:00 (21t30m) gir kveldsdeig 18t (21t15m
      // inkl. kickstart, bulkhvile og elting/forming) med oppstart 20:45 —
      // utenfor natta. (v0.829: vinduet utvidet 30 min da bulkhvilen kom inn i
      // kjeden — intensjonen er uendret: toppkandidaten skal være en dagstart.)
      setUp('2026-08-05T20:30','2026-08-06','18:00');
      const cDay=windowCandidates(new Date('2026-08-06T18:00'),21*60+30).filter(x=>x.best);
      const hDay=document.getElementById('mob-winres').innerHTML;
      const topIsDay=cDay.length&&!cDay[0].night;
      const noBadgeOnTop=topIsDay && hDay.indexOf('maks smak')>=0;
      S.method=saved.method;S.type=saved.type;S.mode=saved.mode;S.temp=saved.temp;S.winStart=saved.win;
      S.hurtigH=saved.hurtigH;S.kveldH=saved.kveldH;S.cold=saved.cold;
      try{ mobShowTab('settings'); mobSetMode(uiMode()); }catch(e){}
      return {nightBounds, allNight, flaggedInUI, earlyOffered, startAtOk, earlyMovesBake,
              bakeKept, topIsDay, noBadgeOnTop,
              nightList:cNight.map(x=>x.method+':'+x.best.val+(x.night?'/natt':'')),
              dayTop:cDay.length?cDay[0].method+':'+cDay[0].best.val+(cDay[0].night?'/natt':''):null};
    }""")
    ok105 = all(r105.get(k) for k in ['nightBounds','allNight','flaggedInUI','earlyOffered','startAtOk','earlyMovesBake','bakeKept','topIsDay','noBadgeOnTop'])
    results.append(('window_mode_flags_night_starts_and_offers_earlier_start', ok105, r105))

    # v0.729 (F23): Q10-modellen for Langtidsdeig. Gjæringsbelastningen summeres
    # over INTERVALLENE i den ekte stegkjeden (ikke s.dur — flere steg har dur:0
    # og bærer tiden som avstand til neste steg), med temperatur fra hvert stegs
    # `loc`. Denne testen låser fire ting:
    # (a) kalibreringen — 24t og 72t treffer eksakt det tabellene ga før byttet,
    #     og hele kald-spennet er monotont synkende;
    # (b) kjøleskapstemperatur virker nå gjennom fysikken i stedet for den
    #     gjettede fridgeMult-kurven (F13), og gir et mildere utslag;
    # (c) romtemperatur gir tilnærmet ingen endring i belastning — ikke fordi
    #     romfasene ignoreres, men fordi tf() allerede forlenger dem når det er
    #     kaldt. Modellen BEKREFTER altså tidsskaleringen. Denne assertionen er
    #     verdifull: bryter noen tf()-kompenseringen, spriker belastningen.
    # (d) øvrige metoder er urørt og bruker fortsatt sine egne tabeller.
    r106 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,mel:S.mel,hydro:S.hydro,
                   cold:S.cold,temp:S.temp,fridgeC:S.fridgeC,kveldH:S.kveldH,
                   poolishH:S.poolishH,poolishCold:S.poolishCold,bigaH:S.bigaH};
      S.type='napoletana'; S.mode='start'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
      const fresh=()=>{ _q10Memo={k:null,v:null}; };
      // (a) kalibrering + monotoni
      S.method='standard';
      const cold={};
      for(const c of [24,48,72,96,120]){ S.cold=c; fresh(); cold[c]=R().yDry; }
      const calibrated = cold[24]===1.13 && cold[72]===0.56;   // eksakt som før F23
      let monotone=true;
      const ks=[24,48,72,96,120];
      for(let i=1;i<ks.length;i++) if(cold[ks[i]]>=cold[ks[i-1]]) monotone=false;
      // (b) kjøleskapstemperatur
      S.cold=48; const fr={};
      for(const f of [1,3,5,7]){ S.fridgeC=f; fresh(); fr[f]=R().yDry; }
      const fridgeDir = fr[1]>fr[3] && fr[3]>fr[5] && fr[5]>fr[7];
      const fridgeGentler = (fr[1]/fr[3]) < 1.3;   // mildere enn den gamle 1,3×-gjetningen
      S.fridgeC=3;
      // (c) romtemperatur: belastningen skal være tilnærmet uendret
      const loads={};
      for(const t of [18,22,26]){ S.temp=t; fresh(); loads[t]=currentFermentLoad(); }
      const spread=Math.abs(loads[26]-loads[18])/loads[22];
      const tempCompensated = spread<0.02;
      S.temp=22; fresh();
      // memo + rekursjonsvakt: to like kall, og ingen krasj under beregning
      const l1=currentFermentLoad(), l2=currentFermentLoad();
      const memoStable = l1===l2 && typeof l1==='number' && l1>0;
      // (d) øvrige metoder urørt — fortsatt tabellproduktet
      S.method='poolish'; S.poolishCold=false; S.poolishH=14; S.cold=24; fresh();
      const plExpect=Math.round(S.mel*BYEAST[S.type]/100*coldMultForHours(24)*prefermentYeastMult()*fridgeYeastMult()*100)/100;
      const poolishUnchanged=R().yDry===plExpect;
      S.method='biga'; S.bigaH=18; S.cold=48; fresh();
      const bgExpect=Math.round(S.mel*BYEAST[S.type]/100*coldMultForHours(48)*prefermentYeastMult()*fridgeYeastMult()*100)/100;
      const bigaUnchanged=R().yDry===bgExpect;
      S.method='kveld'; S.kveldH=10; fresh();
      const kvExpect=Math.round(S.mel*BYEAST[S.type]/100*(KCOLDMULT[10]||2.0)*fridgeYeastMult()*100)/100;
      const kveldUnchanged=recipeFor().yDry===kvExpect;
      Object.assign(S,saved); fresh();
      return {calibrated, monotone, fridgeDir, fridgeGentler, tempCompensated, memoStable,
              poolishUnchanged, bigaUnchanged, kveldUnchanged,
              cold, fridge:fr, spread:Math.round(spread*10000)/10000};
    }""")
    ok106 = all(r106.get(k) for k in ['calibrated','monotone','fridgeDir','fridgeGentler','tempCompensated','memoStable','poolishUnchanged','bigaUnchanged','kveldUnchanged'])
    results.append(('q10_model_calibrated_for_standard_others_unchanged', ok106, r106))

    # v0.730: preferanse i Fra–til, tre deler.
    # (C) metodefilteret fra Smart-plan gjelder nå også her — skrur du av en
    #     metode du aldri lager, forsvinner den fra lista. Det gjorde det
    #     samtidig trygt å ta inn Poolish og Biga (holdt utenfor i v0.725 fordi
    #     lista ville blitt lang — nå styrer brukeren lengden selv).
    # (B) favoritten løftes med samme milde vekt som nattestraffen (3t), men
    #     ALDRI i det stille: vinner den over noe med mer gjæringstid, står
    #     prislappen på kortet. Er den klart dårligere, vinner den ikke.
    # (3) Passer favoritten ikke, er det nyttigste svaret hva du må FLYTTE —
    #     favoritten sorteres først blant de som ikke passer, og begge utveier
    #     (start tidligere / stek senere) er ett trykk unna.
    # v0.777: datoene flyttet 2026→2027. De var hardkodet i nær framtid og ble
    # passert av veggklokka — og da skjuler den nye «start tidligere må være
    # mulig»-regelen knappen helt riktig, siden forslaget peker på fortida.
    # Scenariet må ligge i framtida for å teste det det skal teste.
    r107 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,temp:S.temp,win:S.winStart,fav:S.favMethod,
                   cold:S.cold,hurtigH:S.hurtigH,kveldH:S.kveldH,poolishH:S.poolishH,bigaH:S.bigaH};
      const savedFilter={}; BETA_METHOD_DEFS.forEach(([k])=>savedFilter[k]=betaMethodAllowed(k));
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.temp=22; S.favMethod=null;
      mobShowTab('settings'); wizGoto(1);
      document.getElementById('mob-ed').value='2027-08-08';
      document.getElementById('mob-et').value='18:00';
      mobSetMode('window');
      document.getElementById('mob-wd').value='2027-08-06';
      document.getElementById('mob-wt').value='16:00';
      renderWindowPicker();
      const bake=new Date('2027-08-08T18:00'), win=50*60;
      const names=c=>c.map(x=>x.method);
      // (C) poolish/biga er med, og filteret virker
      const all=windowCandidates(bake,win);
      const hasPreferments = names(all).includes('poolish') && names(all).includes('biga');
      toggleBetaMethod('hurtig');
      const filtered=names(windowCandidates(bake,win));
      const filterWorks = !filtered.includes('hurtig') && filtered.length===all.length-1;
      toggleBetaMethod('hurtig');
      // (B) favoritt vinner når den er nær — og prislappen regnes ut
      S.favMethod='standard';
      const favWin=windowCandidates(bake,win);
      const favIsTop = favWin[0].method==='standard' && favWin[0].fav===true;
      const costShown = typeof favWin[0].costMin==='number' && favWin[0].costMin>0 && !!favWin[0].costVs;
      renderWindowPicker();
      const hFav=document.getElementById('mob-winres').innerHTML;
      const badgeInUI = /din favoritt/.test(hFav) && /mindre gjæring enn/.test(hFav);
      // favoritt vinner IKKE når den er klart dårligere (hurtig ligger >3t bak)
      S.favMethod='hurtig';
      const weakFav=windowCandidates(bake,win);
      const weakFavNotTop = weakFav[0].method!=='hurtig';
      // (3) trangt vindu: favoritten passer ikke -> først blant dem, med utveier
      S.favMethod='biga';
      document.getElementById('mob-ed').value='2027-08-07';
      document.getElementById('mob-wt').value='10:00';
      renderWindowPicker();
      const tight=windowCandidates(new Date('2027-08-07T18:00'),32*60);
      const noFit=tight.filter(c=>!c.best);
      const favFirstAmongNoFit = noFit.length>1 && noFit[0].method==='biga';
      // v0.795: en metode som ikke passer maa baere med seg verdien utveiene
      // skal sette - ellers gjoer «stek senere» ingenting. Mania er unntaket, og
      // et ekte et: den har ingen justerbar variabel (tom key), og da SKAL
      // minVal vaere null. Vakten holder fortsatt for alle med skrue.
      const hasMinVal = noFit.every(c => c.key ? typeof c.minVal==='number' : c.minVal===null)
                     && noFit.some(c => c.key);
      const h=document.getElementById('mob-winres').innerHTML;
      const firstShift=(h.match(/applyWindowShiftBake\\('(\\w+)','(\\w+)',(\\d+),(\\d+)\\)/)||[]);
      const btnIsFav = firstShift[1]==='biga';
      const actionable = /slik får du den til/.test(h) && /applyWindowShiftStart/.test(h);
      // trykk «stek senere» -> metoden settes og steketiden flyttes
      const bakeBefore=document.getElementById('mob-ed').value+' '+document.getElementById('mob-et').value;
      applyWindowShiftBake(firstShift[1],firstShift[2],parseInt(firstShift[3]),parseInt(firstShift[4]));
      const shiftApplied = S.method==='biga' &&
        (document.getElementById('mob-ed').value+' '+document.getElementById('mob-et').value)!==bakeBefore;
      // å skru AV favorittmetoden skal fjerne favoritt-status
      S.favMethod='biga'; toggleBetaMethod('biga');
      const favClearedOnDisable = S.favMethod===null;
      toggleBetaMethod('biga');
      BETA_METHOD_DEFS.forEach(([k])=>{ if(betaMethodAllowed(k)!==savedFilter[k]) toggleBetaMethod(k); });
      Object.assign(S,saved);
      try{ mobShowTab('settings'); mobSetMode(uiMode()); }catch(e){}
      return {hasPreferments, filterWorks, favIsTop, costShown, badgeInUI, weakFavNotTop,
              favFirstAmongNoFit, hasMinVal, btnIsFav, actionable, shiftApplied, favClearedOnDisable,
              order:names(all), cost:favWin[0].costMin, costVs:favWin[0].costVs};
    }""")
    ok107 = all(r107.get(k) for k in ['hasPreferments','filterWorks','favIsTop','costShown','badgeInUI','weakFavNotTop','favFirstAmongNoFit','hasMinVal','btnIsFav','actionable','shiftApplied','favClearedOnDisable'])
    results.append(('window_favourite_weighting_filter_and_actionable_shortfall', ok107, r107))

    # v0.731: mengdelinja i statuslinja (antall · mel · gjær) — du ser HVA du
    # skal blande samtidig med NÅR. Den leses fra recipeFor()/pc(), samme kilde
    # som Oppskrift-fanen og Kopier (F17), så testen sjekker nettopp at den ikke
    # kan sprike: linja må matche recipeFor for HVER metode — inkludert Mania,
    # som har sine egne tall (0,85g mot standardens BYEAST-baserte).
    r108 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode,mel:S.mel,gjaer:S.gjaer};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.mel=500; S.mode='start'; S.gjaer='torr';
      const out={}; let allMatch=true, allOneLine=true;
      for(const m of ['standard','poolish','biga','mania','hurtig','kveld']){
        S.method=m; mobShowTab('plan'); mobGen();
        const h=document.getElementById('mob-plan-content').innerHTML;
        const rec=recipeFor(), p=pc();
        // v0.732: ikon og fet skrift fjernet — linja finnes på innholdet sitt.
        const line=(h.match(new RegExp('>('+p.count+' stk · [^<]+)<'))||[])[1]||'';
        // må stemme med den ENE ingredienskilden, nå inkl. hydrering
        const ok = line.includes(p.count+' stk') && line.includes(rec.flour+'g mel')
                && line.includes(rec.hydro+'%') && line.includes(rec.yDry+'g tørrgjær');
        if(!ok) allMatch=false;
        // vann/salt/olje/sukker holdes ute — de brøt linja og er utledbare
        if(/vann|salt|olje|sukker/.test(line)) allOneLine=false;
        if(/🧾/.test(line)) allOneLine=false;
        out[m]=line;
      }
      // fersk gjær skal følge med
      S.method='standard'; S.gjaer='fersk'; mobGen();
      const hF=document.getElementById('mob-plan-content').innerHTML;
      const freshLine=(hF.match(new RegExp('>('+pc().count+' stk · [^<]+)<'))||[])[1]||'';
      const freshOk=freshLine.includes(recipeFor().yFresh+'g fersk gjær');
      // Mania har egne tall — linja skal IKKE vise standardens
      const maniaDiffers = out.mania!==out.standard;
      Object.assign(S,saved); mobGen();
      return {allMatch, allOneLine, freshOk, maniaDiffers, lines:out, freshLine};
    }""")
    ok108 = all(r108.get(k) for k in ['allMatch','allOneLine','freshOk','maniaDiffers'])
    results.append(('status_bar_amount_line_matches_recipefor_all_methods', ok108, r108))

    # v0.733: rapportert fra produksjon ved «Større tekst» — tidspunktet i
    # steg-kortet ble kuttet av høyre kant (målt 43px ved fs-xlarge, 88px ved
    # fs-xxlarge). Årsaken var at .mob-stim har white-space:nowrap (bevisst, fra
    # v0.694, så datoen ikke brekker midt i) mens venstre marg brukte to
    # kontroller — hake OG nummer — på én funksjon.
    # Fikset ved å (a) flytte nummeret INN i haken (frigjør ~30px) og (b) skille
    # varigheten ut som egen enhet, så den kan brytes ned uten å splitte datoen.
    # Denne testen er den generelle invarianten som manglet: tidsteksten skal
    # ALDRI stikke utenfor kortet, ved noen tekststørrelse.
    r109 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mode:S.mode};
      const savedFs=['fs-large','fs-xlarge','fs-xxlarge'].filter(c=>document.body.classList.contains(c));
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.method='standard'; S.mode='start';
      const out={overflow:{}, nowrapKept:true};
      for(const cls of ['','fs-large','fs-xlarge','fs-xxlarge']){
        document.body.classList.remove('fs-large','fs-xlarge','fs-xxlarge');
        if(cls) document.body.classList.add(cls);
        mobShowTab('plan'); mobGen();
        const step=document.querySelector('#mob-plan-content .mob-step');
        if(!step){ out.overflow[cls||'std']=null; continue; }
        const sr=step.getBoundingClientRect();
        const tims=[...step.querySelectorAll('.mob-stim')];
        // v0.694-kontrakten består: hver tidsenhet er fortsatt nowrap
        tims.forEach(t=>{ if(getComputedStyle(t).whiteSpace!=='nowrap') out.nowrapKept=false; });
        out.overflow[cls||'std']=Math.max(...tims.map(t=>Math.round(t.getBoundingClientRect().right-sr.right)));
      }
      document.body.classList.remove('fs-large','fs-xlarge','fs-xxlarge');
      savedFs.forEach(c=>document.body.classList.add(c));
      mobGen();
      // haken bærer nummeret, og ✓ når den er avhaket
      const chkBefore=document.querySelector('#mob-plan-content .mob-stepchk');
      const showsNumber = chkBefore && chkBefore.textContent.trim()==='1' && chkBefore.classList.contains('num');
      toggleStepDone(0);
      const chkAfter=document.querySelector('#mob-plan-content .mob-stepchk');
      const showsCheck = chkAfter && chkAfter.textContent.trim()==='✓' && chkAfter.classList.contains('on');
      toggleStepDone(0);
      // den gamle separate nummer-sirkelen skal være borte (én kontroll, ikke to)
      const noSeparateNum = !document.querySelector('#mob-plan-content .mob-sn');
      Object.assign(S,saved); mobGen();
      out.fitsEverywhere = Object.values(out.overflow).every(v=>v===null||v<=0);
      out.showsNumber=showsNumber; out.showsCheck=showsCheck; out.noSeparateNum=noSeparateNum;
      return out;
    }""")
    ok109 = all(r109.get(k) for k in ['fitsEverywhere','nowrapKept','showsNumber','showsCheck','noSeparateNum'])
    results.append(('step_time_never_overflows_at_any_font_size', ok109, r109))

    # v0.734: Fokus-knappen sa «ett steg om gangen» — det beskriver en
    # BEGRENSNING, mens modusen faktisk gir to gevinster: stor tekst og at
    # skjermen ikke sovner (wake lock). Etiketten sier nå gevinsten, med navnet
    # stort og forklaringen i mindre skrift under (bevisst to linjer, ikke et
    # uhell — dagens ettlinjes tekst brakk uansett ved større tekststørrelser).
    # Testen låser at wake lock nevnes: det er hele grunnen til at Fokus er en
    # egen modus og ikke bare en scrollbar liste.
    r110 = page.evaluate("""() => {
      const saved={method:S.method,mode:S.mode};
      window._planChosen=true; setLayout('mob'); S.method='standard'; S.mode='start';
      mobShowTab('plan'); mobGen();
      const btn=[...document.querySelectorAll('#mob-plan-content button')].find(b=>/Fokus/.test(b.textContent));
      const sub=btn?btn.querySelector('span'):null;
      const txt=btn?btn.textContent:'';
      const title=btn?(btn.getAttribute('title')||''):'';
      // NB: må måles FØR restore-render — mobGen() bygger DOM på nytt, og
      // getComputedStyle på en frakoblet node gir tomme verdier.
      const subSmaller = !!sub && parseFloat(getComputedStyle(sub).fontSize) < parseFloat(getComputedStyle(btn).fontSize);
      Object.assign(S,saved); mobGen();
      return {
        hasButton:!!btn,
        keepsName:/Fokus/.test(txt),
        mentionsWakeLock:/sovner ikke/i.test(txt),
        mentionsLargeText:/stor tekst/i.test(txt),
        noLimitWording:!/ett steg om gangen/i.test(txt),
        hasSmallerSub: subSmaller,
        titleExplains:/våken/i.test(title)
      };
    }""")
    ok110 = all(r110.get(k) for k in ['hasButton','keepsName','mentionsWakeLock','mentionsLargeText','noLimitWording','hasSmallerSub','titleExplains'])
    results.append(('focus_button_states_benefit_not_limitation', ok110, r110))

    # v0.735: midlertidig pause i «ledig tid» (fridag/ferie). To ting må holde,
    # og de trekker i hver sin retning:
    #  1) pausen må slå ut ALLE oppslag — både inPizzatidWindow og outsidePizzatid,
    #     inkludert 08–16-fallbacket som gjelder før timeplanen er lastet;
    #  2) den må IKKE røre natten. Natt er en egen regel i tidsplanen, og hvis
    #     Smart-plan sluttet å advare om elting kl. 03 mens tidsplanen fortsatt
    #     gjorde det, ville de to skjermene motsagt hverandre.
    # Utløpet testes på verdien, ikke med en timer: et passert tidsstempel må lese
    # som «på igjen» uten at noe har kjørt i mellomtiden.
    r111 = page.evaluate("""() => {
      const KEY='pizzatidOffUntil';
      const saved=localStorage.getItem(KEY);
      const savedSched=window._pizzatidSchedule;
      window._pizzatidSchedule=defaultPizzatidSchedule();
      // Onsdag i standardmalen: ledig 16:00–23:30 og 06:30–08:00 → 11:00 er opptatt.
      const WED=3;
      const offNormally = !inPizzatidWindow(11,0,WED) && outsidePizzatid(11,0,WED);
      const nightNormally = !inPizzatidWindow(3,0,WED);

      localStorage.setItem(KEY, String(Date.now()+3600e3));
      const isOff = pizzatidIsOff();
      const busyNowFree = inPizzatidWindow(11,0,WED) && !outsidePizzatid(11,0,WED);
      const nightStillNight = !inPizzatidWindow(3,0,WED);
      // Fallbacket (timeplan ikke lastet) må også vike for pausen.
      window._pizzatidSchedule=null;
      const fallbackYields = !outsidePizzatid(11,0,WED);
      window._pizzatidSchedule=defaultPizzatidSchedule();
      const bannerOn = pizzatidOffBannerHTML();

      // Utløpt tidsstempel = på igjen, uten opprydding.
      localStorage.setItem(KEY, String(Date.now()-1000));
      const expiredIsOn = !pizzatidIsOff() && outsidePizzatid(11,0,WED);
      const bannerOff = pizzatidOffBannerHTML();

      // «Ut dagen» = midnatt i natt, ikke 24 timer fram.
      const mid=new Date(); mid.setHours(24,0,0,0);
      const endsAtMidnight = pizzatidEndOfToday()===mid.getTime();

      // Lenka tilbys bare på det anbefalte kortet, og aldri på en nattkonflikt —
      // pausen løser ikke natt, så knappen ville lovet noe den ikke holder.
      const d=new Date(); d.setHours(11,0,0,0);
      const n=new Date(); n.setHours(3,0,0,0);
      const dayConf=[{title:'Elte deigen',atIso:d.toISOString(),dur:20,passive:false}];
      const nightConf=[{title:'Elte deigen',atIso:n.toISOString(),dur:20,passive:false}];
      const re=/Se bort fra ledig tid/;
      const onWinner = re.test(betaWhenRow(dayConf,true));
      const notOnAlts = !re.test(betaWhenRow(dayConf,false));
      const notOnNight = !re.test(betaWhenRow(nightConf,true));

      if(saved===null) localStorage.removeItem(KEY); else localStorage.setItem(KEY,saved);
      window._pizzatidSchedule=savedSched;
      return {offNormally,nightNormally,isOff,busyNowFree,nightStillNight,fallbackYields,
              expiredIsOn,endsAtMidnight,onWinner,notOnAlts,notOnNight,
              bannerShowsWayOut:/Slå på igjen/.test(bannerOn), bannerHiddenWhenOn:bannerOff===''};
    }""")
    ok111 = all(r111.get(k) for k in [
        'offNormally','nightNormally','isOff','busyNowFree','nightStillNight','fallbackYields',
        'expiredIsOn','endsAtMidnight','onWinner','notOnAlts','notOnNight',
        'bannerShowsWayOut','bannerHiddenWhenOn'])
    results.append(('pizzatid_pause_frees_day_but_not_night', ok111, r111))

    # v0.740 (F25): pausen kan nå vare ut UKA, ikke bare ut dagen. Tre ting må
    # holde, og alle tre er steder en lengre pause kan gjøre skade:
    #  1) grensen — «ut uka» er midnatt natt til mandag, uansett hvilken ukedag
    #     du trykker den, og den må tåle begge sommertid-overgangene (setDate over
    #     en klokkeomstilling er den klassiske måten å bomme med én time på).
    #  2) merkelappen — den LESES ut av tidsstempelet, ikke ut av knappen som ble
    #     trykket. En pause som varer en uke og sier «til midnatt» er en stille
    #     feil: appen slutter å ta hensyn til timeplanen, og du vet ikke hvorfor.
    #  3) semantikken — en ukespause må frigjøre de samme timene som en dagspause,
    #     og fortsatt IKKE røre natten. Lengre varighet skal ikke endre hva pausen
    #     betyr, bare hvor lenge den gjelder.
    r118 = page.evaluate("""() => {
      const KEY='pizzatidOffUntil';
      const saved=localStorage.getItem(KEY);
      const savedSched=window._pizzatidSchedule;
      window._pizzatidSchedule=defaultPizzatidSchedule();

      // 1) Grensen, over en hel uke. 2027-03-01 er en mandag.
      const uker=[], likeDager=[];
      for(let i=0;i<7;i++){
        const n=new Date(2027,2,1+i,14,30,0);
        const u=new Date(pizzatidEndOfWeek(n));
        // Alltid midnatt natt til mandag (getDay()===1, klokka 00:00 lokalt).
        uker.push(u.getDay()===1 && u.getHours()===0 && u.getMinutes()===0);
        likeDager.push(pizzatidEndOfWeek(n)===pizzatidEndOfToday(n));
      }
      const alltidSøndagKveld = uker.every(Boolean);
      // Kun søndag (indeks 6 i løkka over) sammenfaller med «ut dagen».
      const kunSøndagLik = likeDager.filter(Boolean).length===1 && likeDager[6]===true;

      // Sommertid: vår (28.03.2027 fram) og høst (31.10.2027 tilbake).
      const vår=new Date(pizzatidEndOfWeek(new Date(2027,2,22,14,0,0)));
      const høst=new Date(pizzatidEndOfWeek(new Date(2027,9,25,14,0,0)));
      const dstHolder = vår.getHours()===0 && vår.getMinutes()===0
                     && høst.getHours()===0 && høst.getMinutes()===0;

      // 2) Merkelappen avledes av tidsstempelet.
      const ons=new Date(2027,2,3,14,0,0);
      const søn=new Date(2027,2,7,14,0,0);
      const merkeDag  = pizzatidOffLabel(pizzatidEndOfToday(ons),ons);
      const merkeUke  = pizzatidOffLabel(pizzatidEndOfWeek(ons),ons);
      const merkeSøn  = pizzatidOffLabel(pizzatidEndOfWeek(søn),søn);
      const merkelappStemmer = merkeDag==='til midnatt'
                            && merkeUke==='ut søndag'
                            && merkeSøn==='til midnatt';   // søndag: uke === dag

      // Banneret må vise den ekte varigheten, ikke en hardkodet «til midnatt».
      localStorage.setItem(KEY, String(pizzatidEndOfWeek()));
      const bannerUke = pizzatidOffBannerHTML();
      const ukeErLenger = pizzatidEndOfWeek()!==pizzatidEndOfToday();
      const bannerLyverIkke = !ukeErLenger || !/til midnatt|until midnight/.test(bannerUke);

      // 3) Semantikken er uendret: opptatt blir ledig, natt er fortsatt natt.
      const WED=3;
      const ukeFrigjør = inPizzatidWindow(11,0,WED) && !outsidePizzatid(11,0,WED);
      const ukeRørerIkkeNatt = !inPizzatidWindow(3,0,WED);

      // Kontrollen: nøyaktig ett valgt segment i hver tilstand, og «ut uka» vises
      // bare når den faktisk betyr noe annet enn «ut dagen» (dvs. ikke på søndag).
      const trykt=h=>(h.match(/aria-pressed="true"/g)||[]).length;
      const knapper=h=>(h.match(/<button/g)||[]).length;
      localStorage.setItem(KEY, String(pizzatidEndOfWeek()));
      const cUke=pizzatidOffControlHTML();
      localStorage.setItem(KEY, String(pizzatidEndOfToday()));
      const cDag=pizzatidOffControlHTML();
      localStorage.removeItem(KEY);
      const cPå=pizzatidOffControlHTML();
      const éttValgt = trykt(cUke)===1 && trykt(cDag)===1 && trykt(cPå)===1;
      const riktigAntall = knapper(cPå)===(ukeErLenger?3:2);
      const ukeknappStyrt = /setPizzatidOffWeek/.test(cPå)===ukeErLenger;
      // Kontrollen må ha veien ut, ellers er den en blindvei.
      const harVeiUt = /clearPizzatidOff/.test(cUke);

      // Lenka på konfliktkortet er UENDRET — ett trykk, ut dagen. Den skal ikke
      // ha vokst til et valg i det øyeblikket du bare vil videre.
      const d=new Date(); d.setHours(11,0,0,0);
      const dayConf=[{title:'Elte deigen',atIso:d.toISOString(),dur:20,passive:false}];
      const rad=betaWhenRow(dayConf,true);
      const lenkaUendret = /Se bort fra ledig tid/.test(rad) && !/setPizzatidOffWeek/.test(rad);

      if(saved===null) localStorage.removeItem(KEY); else localStorage.setItem(KEY,saved);
      window._pizzatidSchedule=savedSched;
      return {alltidSøndagKveld,kunSøndagLik,dstHolder,merkelappStemmer,bannerLyverIkke,
              ukeFrigjør,ukeRørerIkkeNatt,éttValgt,riktigAntall,ukeknappStyrt,harVeiUt,
              lenkaUendret,merkeDag,merkeUke,merkeSøn};
    }""")
    ok118 = all(r118.get(k) for k in [
        'alltidSøndagKveld', 'kunSøndagLik', 'dstHolder', 'merkelappStemmer', 'bannerLyverIkke',
        'ukeFrigjør', 'ukeRørerIkkeNatt', 'éttValgt', 'riktigAntall', 'ukeknappStyrt',
        'harVeiUt', 'lenkaUendret'])
    results.append(('pizzatid_pause_can_last_the_week_and_says_so', ok118, r118))

    # v0.736: Langtidsdeigen ba deg helle ALT vannet i melet under autolysen, og
    # steget etter ba deg løse gjæren «i litt vann». Det vannet fantes ikke — og
    # hentet du nytt fra springen, sprakk både deigvekten og hydreringen.
    # Testen låser at delene SUMMERER seg til totalen, ikke bare at teksten er
    # endret: det er regnestykket som var feil, ikke ordlyden.
    r112 = page.evaluate("""() => {
      const saved={method:S.method,mel:S.mel,hydro:S.hydro,kjokkenmaskin:S.kjokkenmaskin,cold:S.cold};
      const out={}; let allSum=true, allNoVague=true, allWhyOk=true, allInNeeds=true;
      for(const km of ['ankarsrum','manuell','annen']){
        for(const mel of [300,500,1000]){
          S.method='standard'; S.mel=mel; S.hydro=65; S.kjokkenmaskin=km; S.cold=48;
          const st=stepsForAnchor(new Date(2020,0,1,12,0));
          const total=recipeFor(S).water;
          // v0.824: gjærvannet bor nå i kicksteget (st[1]); eltesteget er st[2].
          const s1=st[0], s2=st[1], s3=st[2];
          // Autolysemengden og gjærvannet leses ut av selve teksten brukeren ser.
          const m1=s1.desc.match(/Hell (\\d+)g/);
          const m2=s2.desc.match(/ut i (\\d+)g lunkent vann/);
          const held=s1.desc.match(/hold av (\\d+)g vann/);
          const sum = m1&&m2 ? (+m1[1] + +m2[1]) : -1;
          if(sum!==total) { allSum=false; out['sum_'+km+'_'+mel]=[sum,total]; }
          // Samme tall må stå begge steder — ellers holder du av 20g og bruker 15g.
          if(!held || +held[1]!==(m2?+m2[1]:-1)) allSum=false;
          // Ingen «litt vann» igjen noe sted: det var nettopp vagheten som skjulte feilen.
          if(/i litt vann/.test(s1.desc+s2.desc+s3.desc+s3.substeps.join(' '))) allNoVague=false;
          // «Hvorfor»-teksten sa at gjæren løses i vannet «på forhånd» — altså før
          // autolysen, som er umulig når autolysen er steg 1.
          if(/på forhånd/.test(s3.why||'')) allWhyOk=false;
          // Det avsatte vannet må stå i «du trenger» på steget der det brukes,
          // ellers står du med gjæren og uten vann å løse den i.
          const n1=s1.needs.join(' '), n2=s2.needs.join(' ');
          if(!/vann/.test(n2) || !new RegExp('\\\\b'+(total-(m2?+m2[1]:0))+'g vann').test(n1)) allInNeeds=false;
        }
      }
      Object.assign(S,saved);
      return {allSum,allNoVague,allWhyOk,allInNeeds,...out};
    }""")
    ok112 = all(r112.get(k) for k in ['allSum','allNoVague','allWhyOk','allInNeeds'])
    results.append(('autolyse_holds_back_water_for_the_yeast', ok112, r112))

    # v0.737: stekesteget har alltid sagt at ovnen trenger 15–20 min (pizzaovn)
    # eller minst 45 min (vanlig ovn med stein), men tidsplanen gikk rett fra
    # «ferdig temperert» til «stek». Kravet dukket altså opp i det øyeblikket det
    # var for sent å innfri. Kritisk her: steget må IKKE flytte gjærmengden.
    # `loc` mater temperaturmodellen (stepTempC), så et steg med loc:'ovn' ville
    # slettet forvarmingsminuttene fra romtemperaturlasten og dermed endret
    # gjæren for alle. loc:'rom' + dispLoc:'ovn' deler intervallet i to like
    # varme deler — testen låser at lasten er BIT FOR BIT den samme.
    r113 = page.evaluate("""() => {
      const saved={method:S.method,oven:S.oven,type:S.type,mel:S.mel,hydro:S.hydro,cold:S.cold};
      const A=new Date(2020,0,1,18,0);
      const cases=[
        ['standard','vanlig','napoletana',45],['standard','pizza','napoletana',20],
        ['standard','vanlig','newyork',45],   ['standard','vanlig','langpanne',20],
        ['poolish','vanlig','napoletana',45], ['biga','pizza','napoletana',20]
      ];
      let present=true, rightGap=true, beforeBake=true, afterTakeout=true,
          locIsRoom=true, dispIsOven=true, loadUnchanged=true, mentionsStone=true;
      const detail={};
      for(const [m,oven,type,want] of cases){
        S.method=m; S.oven=oven; S.type=type; S.mel=500; S.hydro=65; S.cold=48;
        const st=stepsForAnchor(A);
        const i=st.findIndex(s=>/Sett på ovnen/.test(s.title));
        if(i<0){ present=false; detail[m+'_'+oven+'_'+type]='mangler'; continue; }
        const s=st[i], bake=st[st.length-1];
        const gap=Math.round((bake.at-s.at)/60000);
        if(gap!==want){ rightGap=false; detail[m+'_'+oven+'_'+type]=[gap,want]; }
        if(i!==st.length-2) beforeBake=false;
        const tu=st.findIndex(x=>/Ta ut av kj/.test(x.title));
        if(!(tu>=0 && s.at>st[tu].at)) afterTakeout=false;
        if(s.loc!=='rom') locIsRoom=false;
        if(s.dispLoc!=='ovn') dispIsOven=false;
        // Selve kravet: gjærmodellen skal ikke merke at steget er der.
        const without=st.filter(x=>!/Sett på ovnen/.test(x.title));
        const a=fermentLoadHours(st), b=fermentLoadHours(without);
        if(a===null||b===null||Math.abs(a-b)>1e-9) loadUnchanged=false;
        // Vanlig ovn + stein er hele grunnen til at 45 min ikke er 20.
        const wantsStone = oven!=='pizza' && (type==='napoletana'||type==='newyork');
        if(wantsStone !== /stein/.test(s.desc)) mentionsStone=false;
      }
      Object.assign(S,saved);
      return {present,rightGap,beforeBake,afterTakeout,locIsRoom,dispIsOven,
              loadUnchanged,mentionsStone,...detail};
    }""")
    ok113 = all(r113.get(k) for k in ['present','rightGap','beforeBake','afterTakeout',
                                      'locIsRoom','dispIsOven','loadUnchanged','mentionsStone'])
    results.append(('plan_schedules_oven_preheat_without_moving_yeast', ok113, r113))

    # v0.738: formesteget sto merket «❄️ Kjøleskap», men de 15 minuttene med
    # deling, veiing og runding skjer på benken — kjøleskapet er først der på
    # slutten. Rettet med dispLoc, IKKE med loc: `loc` mater temperaturmodellen,
    # og å flytte den ville endret gjærmengden for alle (se F26 i backloggen).
    # Testen låser begge sider av det valget — riktig merkelapp OG urørt gjær —
    # slik at ingen senere «rydder bort» dispLoc i den tro at loc er nok.
    r114 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,mel:S.mel,hydro:S.hydro,cold:S.cold,lang:window._lang};
      let labelIsBench=true, locStillFridge=true, yeastUnchanged=true, enToo=true;
      const detail={};
      for(const m of ['standard','poolish','biga']){
        S.method=m; S.type='napoletana'; S.mel=500; S.hydro=65; S.cold=48;
        const yBefore=recipeFor(S).yDry;
        const st=stepsForAnchor(new Date(2020,0,1,18,0));
        const s=st.find(x=>/Form emner|Del i langpanner/.test(x.title));
        if(!s){ labelIsBench=false; continue; }
        // Merkelappen brukeren ser skal si benk, på begge språk.
        window._lang='no';
        if(!/Kj\u00f8kkenbenk/.test(LOC[stepLoc(s)]||'')) { labelIsBench=false; detail[m]=LOC[stepLoc(s)]; }
        window._lang='en';
        if(!/Counter/.test(LOC[stepLoc(s)]||'')) enToo=false;
        window._lang='no';
        // Men fysikken skal være urørt — ellers flytter gjæren seg.
        if(s.loc!=='kjol') locStillFridge=false;
        if(recipeFor(S).yDry!==yBefore) yeastUnchanged=false;
      }
      // Ankerpunktene fra F23 må fortsatt stemme eksakt.
      S.method='standard'; S.type='napoletana'; S.mel=500; S.hydro=65;
      S.cold=24; _q10Memo={k:null,v:null}; const y24=R().yDry;
      S.cold=72; _q10Memo={k:null,v:null}; const y72=R().yDry;
      Object.assign(S,saved); window._lang=saved.lang; _q10Memo={k:null,v:null};
      return {labelIsBench,locStillFridge,yeastUnchanged,enToo,
              anchorsHold:(y24===1.13&&y72===0.56), y24, y72, ...detail};
    }""")
    ok114 = all(r114.get(k) for k in ['labelIsBench','locStillFridge','yeastUnchanged','enToo','anchorsHold'])
    results.append(('forming_step_labelled_counter_but_yeast_untouched', ok114, r114))


def _atferd_6a(page, results):

    # ===== LAG 1: INVARIANTENE OVER HELE MATRISEN — flyttet til node (v0.839) =====
    # Invariantene A–H (massebalanse, vaghetslint, forvarming, fakta-kun-i-
    # understeg, råflyt i stegtekst, overmodning på lange hevinger, vann-
    # temperatur, deigball-navnet) bor nå i test_steg.mjs: de leser kun
    # stegkjeder + oppskrift, og etter steglag-utflyttingen (v0.836/v0.838)
    # stopper porten FØR nettleseren når en av dem ryker — med regelnavnet i
    # meldingen. Historikk-kommentarene (v0.736–v0.775-funnene) fulgte med dit.
    #
    # Den ENE biten som krever DOM står igjen her: sjekk-panelet (v0.757) —
    # varslene hentes FERDIG RENDRET, så et varsel som legges til senere er
    # dekket uten at testen kjenner navnet på det. Regelen er den samme som
    # node-sidens invariant_no_raw_floats_in_user_text: mer enn to desimaler
    # i en brukertekst er et regnestykke som har lekket ut.
    VARSEL_SWEEP = """() => {
      const saved={...S};
      const _lang0=window._lang; window._lang='no';
      const out=[];
      for(const m of ['standard','poolish','biga','mania','hurtig','kveld'])
      for(const pkald of (m==='poolish'?[false,true]:[false]))
      for(const t of ['napoletana','newyork','langpanne','chicago','ingenelting'])
      for(const o of ['vanlig','pizza'])
      for(const h of [55,65,80]){
        Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
        S.method=m; S.type=t; S.oven=o; S.mode='start';
        S.mel=500; S.hydro=h; S.cold=48; S.temp=22; S.fridgeC=3; S.gjaer='torr';
        S.hurtigH=4; S.kveldH=10; S.poolishH=14; S.bigaH=18; S.poolishCold=pkald;
        const lbl=m+(pkald?'+kald':'');
        let steps=null;
        try{ steps=stepsForAnchor(new Date(2027,2,3,10,0)); }catch(e){ continue; }
        if(!steps||!steps.length) continue;
        const varsler=(()=>{ try{ window._steps=steps; window._wizStep=3;
          wizCheckRender();
          const el=document.getElementById('wiz-check');
          return el?el.innerText:''; }catch(e){ return ''; } })();
        out.push({m:lbl,t,o,h,varsler});
      }
      Object.assign(S,saved); window._lang=_lang0;
      return out;
    }"""
    vsweep = page.evaluate(VARSEL_SWEEP)
    RAA_FLYT = re.compile(r"\d+[.,]\d{3,}")
    panel_ugly = []
    for d in vsweep:
        for m in RAA_FLYT.findall(str(d.get("varsler") or "")):
            panel_ugly.append(f"{d['m']}/{d['t']}/{d['o']}/{d['h']}%: {m}")
    ok118b = len(vsweep) > 0 and not panel_ugly
    results.append(('invariant_no_raw_floats_in_check_panel', ok118b,
                    {'stygge': sorted(set(panel_ugly))[:12],
                     'antall': len(panel_ugly), 'paneler': len(vsweep)}))

    # v0.759: Mania er en AVSKRIFT, ikke en beregning. Kilden er «Lørdagspizza
    # med poolish tilpasset tidsklemma», René Munthe Eik, pizzamani.no,
    # 5. januar 2020. Appen sier selv at gjæren i Mania ikke skal justeres —
    # da må avskriften kunne bevises, ellers er påstanden bare en påstand.
    #
    # En ekstern gjennomgang hevdet at Pizzamani bruker KORTERE sluttid i
    # romtemperatur når emnene først er delt opp, og at våre 10 timer var for
    # mye. Originalteksten sier det motsatte, ordrett: «Deigene skal nå stå i en
    # romtemperatur på 21 grader og heve i 10 timer», pluss «holder seg også
    # fint i romtemperatur i 4 timer». Testen fryser dette, så neste
    # gjennomgang som mener noe annet møter et tall som er etterprøvd.
    KILDE_6 = {  # 6-pizza-kolonnen, ordrett fra oppskriften
        'mel': 934, 'poolishMel': 467, 'poolishVann': 467,
        'poolishYd': 0.52, 'poolishYf': 1.15,
        'vann1': 93, 'vann2': 38, 'salt': 28,
        'hovedYd': 1.07, 'hovedYf': 0.84,
    }
    # 4-pizza-kolonnen. Kildens to kolonner er ikke proporsjonale — hovedgjæren
    # avviker 6,7 % (tørr) og 10,8 % (fersk) — så koeffisientene kan bare treffe
    # den ene. De er kalibrert på 6-pizza. Avvikene under er derfor KJENTE og
    # fryses her, slik at de ikke kan vokse ubemerket.
    KILDE_4 = {
        'mel': 622, 'poolishMel': 311, 'poolishVann': 311,
        'poolishYd': 0.35, 'poolishYf': 0.77,
        'vann1': 62, 'vann2': 25,
    }
    KJENT_AVVIK_4 = {'salt': (18.7, 19), 'hovedYd': (0.71, 0.76), 'hovedYf': (0.56, 0.62)}
    # Fasevarighetene i minutter, lest ut av tilberedelses-teksten.
    KILDE_FASER = {'POOLISH': 720, 'CHILL': 120, 'RISE1': 30,
                   'ROOM1': 75, 'COLDBULK': 600, 'FINAL': 600}

    r130 = page.evaluate("""(mel) => {
      const saved={...S};
      const ut={};
      for(const m of mel){
        S.method='mania'; S.type='napoletana'; S.mel=m; S.oven='pizza';
        S.temp=21; S.fridgeC=4; S.gjaer='torr'; S.mode='start';
        S.gjaertest=false; _q10Memo={k:null,v:null};
        ut[m]=maniaRecipe(m);
      }
      ut.faser={...MANIA_T};
      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return ut;
    }""", [622, 934])

    avvik = []
    for felt, fasit in KILDE_6.items():
        if felt == 'mel':
            continue
        fikk = r130['934'].get(felt)
        if abs(fikk - fasit) > 1e-9:
            avvik.append(f"6-pizza {felt}: {fikk} ≠ kilden {fasit}")
    for felt, fasit in KILDE_4.items():
        if felt == 'mel':
            continue
        fikk = r130['622'].get(felt)
        if abs(fikk - fasit) > 1e-9:
            avvik.append(f"4-pizza {felt}: {fikk} ≠ kilden {fasit}")
    for felt, (vårt, kildens) in KJENT_AVVIK_4.items():
        fikk = r130['622'].get(felt)
        if abs(fikk - vårt) > 1e-9:
            avvik.append(f"4-pizza {felt}: {fikk} — kjent avvik var {vårt} (kilden: {kildens})")
    for fase, minutter in KILDE_FASER.items():
        if r130['faser'].get(fase) != minutter:
            avvik.append(f"fase {fase}: {r130['faser'].get(fase)} min ≠ kilden {minutter} min")
    ok130 = not avvik
    results.append(('mania_matches_the_published_source_exactly', ok130,
                    {'avvik': avvik, 'faser': r130['faser']}))

    # v0.760: en gjennomgang fant en ÅRSAKSPÅSTAND som appens egne tall motsier.
    # Benketid-steget i Kveldsdeig begrunnet den korte tempereringen med at
    # «emnene ikke har vært kalde like lenge». Et emne på 280g er gjennomkaldt
    # etter to–tre timer; etter 18 timer er det nøyaktig like kaldt som ett som
    # har stått i 48. Hvor lenge det har vært kaldt sier ingenting om hvor kaldt
    # det ER.
    #
    # Tallene motsier påstanden på to måter, og begge fryses her:
    #  - Kveldsdeig 24t og Langtidsdeig 48t har IDENTISK gjærmengde, men 120 mot
    #    240 minutters benketid. Kulden kan ikke være forklaringen, og
    #    gjærmengden heller ikke.
    #  - INNAD i Kveldsdeig gir lengre kaldtid LENGRE temperering (90 → 120 min),
    #    stikk motsatt av «kortere fordi mindre kaldt».
    #
    # Massebalanse og vaghetslint kan ikke se dette: en gal begrunnelse har
    # ingen sum å bryte og inneholder ingen vage mengdeord. Eneste måte å fange
    # den på er å teste påstanden mot tallene den handler om.
    r131 = page.evaluate("""() => {
      const saved={...S};
      window._lang='no'; window._planChosen=true; setLayout('mob');
      const base=()=>{ S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22;
        S.fridgeC=3; S.oven='pizza'; S.gjaer='torr'; S.mode='start';
        S.gjaertest=false; _q10Memo={k:null,v:null}; };
      const tempOf=kh=>{ base(); S.method='kveld'; S.kveldH=kh; _q10Memo={k:null,v:null};
        const st=stepsForAnchor(new Date(2027,2,3,10,0));
        const t=st.find(x=>x.title==='Ta ut og temperer');
        return {min:t?t.dur:null, gjaer:recipeFor().yDry, why:t?t.why:''}; };
      const k15=tempOf(15), k18=tempOf(18), k24=tempOf(24);
      base(); S.method='standard'; S.cold=48; _q10Memo={k:null,v:null};
      const std48={gjaer:recipeFor().yDry, temper:Math.round(rtM(240))};

      // Retningen som drepte påstanden: lengre kaldt → LENGRE benketid.
      const lengreKaldtGirLengre = k18.min > k15.min && k24.min >= k18.min;
      // Samme gjær, halve benketida — gjærmengden er heller ingen forklaring.
      const sammeGjaerUlikBenketid =
        Math.abs(k24.gjaer-std48.gjaer) < 1e-9 && std48.temper > k24.min * 1.5;
      // Begrunnelsen skal ikke lenger påstå at emnene er mindre kalde.
      const ingenKuldepaastand = !/ikke har vært (kaldt|kalde) like lenge/.test(k18.why)
                              && !/hasn't been cold as long/.test(k18.why);
      // Den skal si hva som FAKTISK styrer lengden, og gi leseren en regel.
      const harEkteGrunn = /bygget rundt å bake dagen etter/.test(k18.why);
      const harRegel = /gå etter emnet og ikke klokka/.test(k18.why);

      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {lengreKaldtGirLengre, sammeGjaerUlikBenketid, ingenKuldepaastand,
              harEkteGrunn, harRegel,
              tall:{k15:k15.min, k18:k18.min, k24:k24.min,
                    kveld24Gjaer:k24.gjaer, std48Gjaer:std48.gjaer, std48Temper:std48.temper}};
    }""")
    ok131 = all(r131.get(k) for k in
                ['lengreKaldtGirLengre', 'sammeGjaerUlikBenketid', 'ingenKuldepaastand',
                 'harEkteGrunn', 'harRegel'])
    results.append(('bench_rest_reason_matches_the_numbers', ok131, r131))

    # v0.764: tilbakemeldingskortet brakk teksten inni merkelappene. «Mangler
    # mel» ble til «Mangler» / «mel» på hver sin linje, og «✓ nettopp sendt»
    # likeså — de var vanlige inline-spans uten nowrap. Verst med admin-knappene
    # til stede: de har flex-shrink:0, venstre kolonne hadde min-width:0, og ved
    # største skrift ble kortet 683px høyt på en 320px skjerm.
    #
    # Kravene: en merkelapp skal ALDRI brekke internt (én tekstlinje høy), og
    # metadata skal brekke mellom feltene, ikke inni dem. Måles på ekte layout
    # ved største skriftstørrelse — det er der det ryker først.
    r132 = page.evaluate("""async () => {
      const saved={...S};
      window._lang='no'; window._planChosen=true; setLayout('mob');
      const før=currentFontLevel();
      setFontSize('xxlarge');
      const it={id:'t1', category:'mel', message:'I miss some types flour', votes:0,
                createdAt:'2026-08-08T11:36:00Z', submittedBy:'Rune',
                context:{version:'0.764', type:'napoletana', method:'standard'}};
      const catLbl=v=>{ const c=FEEDBACK_CATEGORIES.find(c=>c.v===v); return c?L(c.t,c.tEn):v; };
      const boks=document.createElement('div');
      // Trang, men realistisk: kortbredden i modalen på en 320px-telefon.
      // Bredden må settes i PIKSLER FØR ZOOM — skriftstørrelse-innstillingen
      // bruker CSS zoom, så en boks på 213px males 1,6× så bred ved xxlarge og
      // ingenting rekker å brekke. Nøyaktig samme felle som syncMobLayoutHeight
      // dokumenterer for .mob-layout.
      const z=FS_ZOOM[currentFontLevel()]||1.15;
      boks.style.cssText='position:fixed;left:-9999px;top:0;width:'+Math.round(213/z)+'px';
      boks.innerHTML=feedbackItemHTML(it,{isAdmin:true,isNew:true,hasVoted:false,catLbl});
      document.body.appendChild(boks);
      const kort=boks.querySelector('[id^="fbitem-"]');
      const merker=[...kort.querySelectorAll('span')].filter(x=>/border-radius:6px/.test(x.getAttribute('style')||''));
      // Én tekstlinje. Kan IKKE måles mot fontSize: getBoundingClientRect
      // skalerer med CSS-zoom (skriftstørrelse-innstillingen), computed
      // fontSize gjør det ikke. Sammenlign i stedet med en klon av elementet
      // som er tvunget til én linje — da faller zoomen ut av regnestykket.
      const enLinje=x=>{
        const ref=x.cloneNode(true);
        ref.style.whiteSpace='nowrap';
        ref.style.position='absolute'; ref.style.visibility='hidden';
        x.parentNode.appendChild(ref);
        const h=x.getBoundingClientRect().height, rh=ref.getBoundingClientRect().height;
        ref.remove();
        return rh>0 && h <= rh*1.4;
      };
      const merkerBrekkerIkke = merker.length>=2 && merker.every(enLinje);
      // Metadata: hver bit skal stå hel.
      const biter=[...kort.querySelectorAll('span')].filter(x=>/white-space:nowrap/.test(x.getAttribute('style')||''));
      const biterErHele = biter.length>=4 && biter.every(enLinje);
      const høyde=Math.round(kort.getBoundingClientRect().height);
      boks.remove(); setFontSize(før);
      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {merkerBrekkerIkke, biterErHele, antallMerker:merker.length,
              antallBiter:biter.length, høyde,
              // 683px var før-tilstanden på nøyaktig dette oppsettet.
              kortetErIkkeAbsurdHøyt: høyde < 400};
    }""")
    ok132 = all(r132.get(k) for k in
                ['merkerBrekkerIkke', 'biterErHele', 'kortetErIkkeAbsurdHøyt'])
    results.append(('feedback_card_badges_never_break_mid_word', ok132, r132))

    # v0.765: søkefeltet i Deiger tjente ikke plassen sin. Med en håndfull
    # deiger finner man fram raskere ved å bla, og feltet er den bredeste
    # kontrollen — det dyttet sorteringen ned på egen linje og ga tre kontroller
    # over en liste på fem kort.
    #
    # Det er skjult, ikke slettet: baker man ukentlig i et år er 50 deiger et
    # reelt tall, og da er søk eneste vei til «den med Nuvola».
    #
    # Fella som må voktes: skjuler man feltet mens det ligger en gammel søketekst
    # i filteret, blir lista filtrert av noe brukeren verken ser eller kan fjerne.
    r133 = page.evaluate("""() => {
      const lag=n=>Array.from({length:n},(_,i)=>({
        id:'b'+i, navn:'Deig '+i, method:'poolish',
        finishedAt:'2027-03-0'+((i%9)+1)+'T10:00:00Z'}));
      const bar=n=>{ window._bakesCache=lag(n); return bakeFilterControlsHTML('mob-deiger'); };

      window._deigFilter={q:'',method:'',sort:'newest'};
      const faa=bar(5), mange=bar(12), grenseUnder=bar(11);
      const skjultVedFaa = !/-q"/.test(faa) && !/-q"/.test(grenseUnder);
      const synligVedMange = /-q"/.test(mange);
      // Sorterings- og metodevalget skal stå uansett — de er ikke det som ble fjernet.
      const andreStaar = /-method"/.test(faa) && /-sort"/.test(faa);

      // Gammel søketekst må nullstilles når feltet skjules, ellers filtrerer
      // den i det skjulte.
      window._deigFilter={q:'Nuvola',method:'',sort:'newest'};
      bar(5);
      const gammelSoekNullstilt = (window._deigFilter.q||'')==='';
      // Og den skal overleve når feltet FAKTISK vises.
      window._deigFilter={q:'Nuvola',method:'',sort:'newest'};
      bar(20);
      const soekBevartNaarSynlig = window._deigFilter.q==='Nuvola';

      window._deigFilter={q:'',method:'',sort:'newest'}; window._bakesCache=[];
      return {skjultVedFaa, synligVedMange, andreStaar,
              gammelSoekNullstilt, soekBevartNaarSynlig};
    }""")
    ok133 = all(r133.get(k) for k in
                ['skjultVedFaa', 'synligVedMange', 'andreStaar',
                 'gammelSoekNullstilt', 'soekBevartNaarSynlig'])
    results.append(('dough_search_appears_only_when_the_list_needs_it', ok133, r133))


# v0.837: RENT KUTT — ingen test flyttet eller omdøpt, kun et nytt kuttpunkt
# (samme disiplin som gruppene selv, v0.789). vinke-/klappedelen av gruppe 6, første halvdel (~16 s venting mot ekte kamera-/lydstrøm).
# Segmentet starter fra DEF som alle andre (reset i run_behavioral_tests),
# og kan dermed shardes alene i parallellkjøringen.
def _atferd_6b(page, results):

    # v0.766: vinkestyring i Fokus — bla uten å ta på telefonen, fordi hendene
    # er fulle av deig. Ren frame-differanse: hvert bilde ned til 32×24, energi
    # per kolonne, og tyngdepunktet av energien er hånden.
    #
    # Testes med canvas.captureStream() i stedet for et kamera. Derfor tar
    # vinkStart() en ferdig MediaStream — skilt fra kameratilgangen med vilje,
    # så detektoren kan bevises uten kamera og uten tillatelsesdialog.
    #
    # Fire krav:
    #  - retningen må stemme, og de to veiene må gi HVER SIN handling
    #  - stillstand skal ikke utløse noe. En detektor som blar av seg selv når
    #    du står i ro, blir slått av og aldri slått på igjen.
    #  - kameraet må slippes på ALLE utganger: av-knappen, at Fokus lukkes, og
    #    at appen går i bakgrunnen
    #  - av som standard
    r134 = page.evaluate("""async () => {
      const c=document.createElement('canvas'); c.width=320; c.height=240;
      const g=c.getContext('2d');
      let handX=null;
      const tegn=()=>{ g.fillStyle='#eee'; g.fillRect(0,0,320,240);
        if(handX!==null){ g.fillStyle='#111'; g.fillRect(handX-40,60,80,120); } };
      tegn();
      const logg=[];
      const ekte=window.vinkUtløst;
      window.vinkUtløst=r=>logg.push(r);
      const sveip=async (fra,til)=>{
        for(let i=0;i<=14;i++){ handX=fra+(til-fra)*i/14; tegn(); await new Promise(r=>setTimeout(r,45)); }
        handX=null; tegn(); await new Promise(r=>setTimeout(r,300));
      };

      const avSomStandard = !VINK.på;

      vinkStart(c.captureStream(30));
      await new Promise(r=>setTimeout(r,400));
      await sveip(30,290);
      const enVei=logg.slice();
      await new Promise(r=>setTimeout(r,1400));
      await sveip(290,30);
      const beggeVeier=logg.slice();
      // Stillstand: bare det samme bildet om og om igjen.
      await new Promise(r=>setTimeout(r,1400));
      for(let i=0;i<20;i++){ tegn(); await new Promise(r=>setTimeout(r,45)); }
      const etterRo=logg.slice();

      const finnerBeggeRetninger = beggeVeier.length===2
        && beggeVeier[0]!==beggeVeier[1]
        && beggeVeier.every(x=>x==='neste'||x==='forrige');
      const enVeiGirEttUtslag = enVei.length===1;
      const roUtløserIngenting = etterRo.length===beggeVeier.length;

      // Røring skal IKKE utløse: fram og tilbake uten å ende noe annet sted.
      // Dette er hånden i bollen, eller en visp — den vanligste bevegelsen på
      // et kjøkken, og den som ville gjort funksjonen ubrukelig om den bladde.
      //
      // MERK hva dette IKKE beviser: en person som går forbi bak deg beveger
      // seg jevnt i én retning og ser ut som et vink. Det er en kjent
      // begrensning, ikke noe kravet om konsekvent retning fanger — den
      // avviser bare bevegelse som ikke kommer noen vei.
      await new Promise(r=>setTimeout(r,1400));
      const førRøring=logg.length;
      for(const x of [30,250,30,250,30,250]){
        handX=x; tegn(); await new Promise(r=>setTimeout(r,60));
      }
      handX=null; tegn(); await new Promise(r=>setTimeout(r,300));
      const røringUtløserIngenting = logg.length===førRøring;

      // Kameraet må slippes når man slår av.
      const spor=VINK.strøm ? VINK.strøm.getTracks() : [];
      vinkStopp();
      const stoppetVedAv = VINK.timer===null && !VINK.strøm && !VINK.på
                        && spor.every(t=>t.readyState==='ended');

      // ...og når Fokus lukkes.
      vinkStart(c.captureStream(30));
      await new Promise(r=>setTimeout(r,150));
      closeFocus();
      const stoppetVedLukk = VINK.timer===null && !VINK.strøm;

      // ...og når appen går i bakgrunnen.
      // Siden må faktisk RAPPORTERE at den er skjult — headless-siden er
      // synlig, så uten dette tester vi ingenting.
      vinkStart(c.captureStream(30));
      await new Promise(r=>setTimeout(r,150));
      const ekteVis=Object.getOwnPropertyDescriptor(Document.prototype,'visibilityState');
      Object.defineProperty(document,'visibilityState',{value:'hidden',configurable:true});
      document.dispatchEvent(new Event('visibilitychange'));
      const stoppetVedBakgrunn = VINK.timer===null && !VINK.strøm;
      delete document.visibilityState;
      if(ekteVis) Object.defineProperty(Document.prototype,'visibilityState',ekteVis);

      vinkStopp(); window.vinkUtløst=ekte;
      return {avSomStandard, finnerBeggeRetninger, enVeiGirEttUtslag,
              roUtløserIngenting, røringUtløserIngenting,
              stoppetVedAv, stoppetVedLukk, stoppetVedBakgrunn,
              utslag:beggeVeier};
    }""")
    ok134 = all(r134.get(k) for k in
                ['avSomStandard', 'finnerBeggeRetninger', 'enVeiGirEttUtslag',
                 'roUtløserIngenting', 'røringUtløserIngenting', 'stoppetVedAv',
                 'stoppetVedLukk', 'stoppetVedBakgrunn'])
    results.append(('wave_gesture_reads_direction_and_releases_the_camera', ok134, r134))

    # v0.767: indikatoren. I v0.766 var BARE suksess synlig — vinket du og
    # ingenting skjedde, visste du ikke om kameraet var dødt, om det ikke så
    # deg, eller om vinket var for lite. Stillhet er den verste tilbakemeldingen
    # et gestgrensesnitt kan gi: man veiver stadig hardere og gir opp.
    #
    # Fire tilstander, hver med sitt uttrykk:
    #  - på, men i ro: hånden nedtonet — «jeg lever»
    #  - ser bevegelse: hånden lyser og vokser, prikken følger tyngdepunktet
    #  - så deg, men det kom ikke noen vei: «litt større»
    #  - vink godtatt: «→ Neste»
    #
    # Den tredje er den mest undervurderte: den lærer deg hvor stort et vink må
    # være, i stedet for at du gjetter.
    r135 = page.evaluate("""async () => {
      const c=document.createElement('canvas'); c.width=320; c.height=240;
      const g=c.getContext('2d'); let handX=null;
      const tegn=()=>{ g.fillStyle='#eee'; g.fillRect(0,0,320,240);
        if(handX!==null){ g.fillStyle='#111'; g.fillRect(handX-40,60,80,120); } };
      tegn();
      // Førstegangsforklaringen har sin egen test; her er den kvittert bort.
      try{ localStorage.setItem('pizzaSensorInfo','1'); }catch(e){}
      const ekteGUM=navigator.mediaDevices.getUserMedia;
      navigator.mediaDevices.getUserMedia = async ()=>c.captureStream(30);
      window._planChosen=true; setLayout('mob');
      if(!(window._steps||[]).length) window._steps=stepsForAnchor(new Date(2027,2,3,10,0));
      openFocus();
      await vinkToggle();
      await new Promise(r=>setTimeout(r,450));

      const les=()=>{ const h=document.getElementById('vink-hand'),
                            p=document.getElementById('vink-prikk');
        return {o:h?+h.style.opacity:null, s:h?h.style.transform:null,
                x:p?parseFloat(p.style.left):null}; };
      const iRo=les();

      // MERK at glattingen (VINK.glød som glidende snitt) IKKE er dekket her.
      // Den finnes for å hindre at ikonet strober, men den syntetiske hånden
      // beveger seg jevnt og gir ingen støy å glatte — et ekte kamera flimrer,
      // denne canvasen gjør ikke. Fjernes glattingen, består testen likevel.
      // En sjekk som ikke kan feile er verre enn ingen: den later som dekning
      // som ikke finnes. Derfor står det her i stedet.
      // v0.787: `midt` ble lest på ETT bestemt bilde (i===8). Detektoren tikker
      // hvert 60. ms mens testen tegner hvert 45., så det øyeblikket landet
      // tidvis mellom to tikk — indikatoren sto udnetonet og testen feilet uten
      // at noe var galt. Nå tas det sterkeste utslaget under hele bevegelsen:
      // samme påstand («den lyser når den ser deg»), uten å henge på ett bilde.
      let midt=null;
      for(let i=0;i<=14;i++){ handX=290-260*i/14; tegn();
        await new Promise(r=>setTimeout(r,45));
        if(i>=3){ const n=les(); if(midt===null || (n.o||0)>(midt.o||0)) midt=n; } }
      if(midt===null) midt=les();
      handX=null; tegn(); await new Promise(r=>setTimeout(r,400));
      const kv=document.getElementById('vink-kvittering');
      const etterVink={tekst:kv.textContent, synlig:+kv.style.opacity>0.5};
      await new Promise(r=>setTimeout(r,1600));
      const tilbakeIRo=les();

      // Ekte bevegelse, men kortere enn terskelen.
      // v0.788: reiselengden er blitt et brukervalg, og standarden er senket
      // 0,28 → 0,20. Dette scenariet måler 0,237 i sporet — altså OVER den nye
      // standarden. Det utløser fortsatt ikke (minstetiden stopper det først),
      // men marginen er borte, og en test som består på en annen grunn enn den
      // påstår er en test som ryker neste gang noe flyttes. Derfor låses
      // terskelen til «lang» her, som er nøyaktig den verdien scenariet ble
      // kalibrert mot. Selve valget testes for seg i r156.
      const reiseFør=vinkReiseNavn(); setVinkReise('lang');
      // setVinkReise tegner fokusvisningen paa nytt, saa `kv` over peker naa paa
      // en frakoblet node: hintet skrives til den FRISKE, og testen leste den
      // gamle. Hent den paa nytt her.
      const kv2=document.getElementById('vink-kvittering');
      const idxFør=window._focusIdx;
      kv2.textContent=''; kv2.style.opacity='0';
      // Stort nok til å bli sett, for kort til å telle. Må ha nok frames til
      // at sporet fylles (>=3), ellers dør det som «ingen bevegelse» og
      // hintet uteblir av feil grunn.
      // Like RASKT per frame som et ekte vink — ellers faller hvert bilde under
      // støygulvet og vi tester «ser ingenting» i stedet for «ser deg, men det
      // holdt ikke». Bare kortere: fem frames i stedet for femten.
      let sporMaks=0, sporLen=0;
      for(let i=0;i<=5;i++){ handX=150+i*18; tegn(); await new Promise(r=>setTimeout(r,45));
        if(VINK.spor.length>sporLen) sporLen=VINK.spor.length;
        if(VINK.spor.length>1) sporMaks=Math.max(sporMaks,
          Math.abs(VINK.spor[VINK.spor.length-1].x-VINK.spor[0].x)); }
      // v0.785: her ble hånda FJERNET (handX=null), og det er i seg selv en stor
      // bildeendring. Noen ganger leste detektoren den som et retningsskifte og
      // nullstilte sporet, slik at den akkumulerte reisen falt under hint-grensen
      // og hintet uteble — testen flakket omtrent hver tredje kjøring, med
      // sporMaks 0,26 og tomt hint. Nå holdes hånda i ro i stedet: identiske
      // bilder gir null differanse, som er nettopp den stillheten hint-grenen
      // skal reagere på. Vi tester samme oppførsel, uten transienten.
      for(let i=0;i<12;i++){ tegn(); await new Promise(r=>setTimeout(r,50)); }
      const forLite={tekst:kv2.textContent, synlig:+kv2.style.opacity>0.5,
                     bladdeIkke: window._focusIdx===idxFør};

      setVinkReise(reiseFør);
      closeFocus();
      navigator.mediaDevices.getUserMedia=ekteGUM;
      return {
        hvilerNedtonet: iRo.o!==null && iRo.o<=0.35 && iRo.s==='scale(1)',
        lyserVedBevegelse: midt.o>iRo.o+0.1 && midt.s!=='scale(1)',
        prikkenFølgerHånden: midt.x!==null && Math.abs(midt.x-50)>4,
        falmerTilbake: tilbakeIRo.o<=0.35 && tilbakeIRo.s==='scale(1)',
        sierRetning: etterVink.synlig && /Neste|Next/.test(etterVink.tekst),
        sierForLite: forLite.synlig && /større|bigger/.test(forLite.tekst),
        forLiteBlarIkke: forLite.bladdeIkke,
        detaljer:{iRo, midt, tilbakeIRo, etterVink, forLite, sporMaks, sporLen}
      };
    }""")
    ok135 = all(r135.get(k) for k in
                ['hvilerNedtonet', 'lyserVedBevegelse', 'prikkenFølgerHånden',
                 'falmerTilbake', 'sierRetning', 'sierForLite', 'forLiteBlarIkke'])
    results.append(('wave_indicator_shows_all_four_states', ok135, r135))

    # v0.768: klappestyring. Valgt framfor ekte talegjenkjenning fordi
    # webkitSpeechRecognition sender lyden fra kjøkkenet til Apple eller Google,
    # og det river i stykker den ene egenskapen vinkestyringen har: at
    # ingenting forlater telefonen. Et klapp er en energitopp — den kan måles
    # her.
    #
    # Det som avgjør om dette er brukbart er ikke lydstakken, det er TERSKELEN.
    # Derfor er beslutningen skilt ut som ren funksjon og mates med nivåer
    # direkte: da kan «kjøkkenmaskinen går» testes uten å spille av lyd.
    #
    # Kravet som betyr mest: en JEVN høy lyd skal ikke utløse noe, uansett hvor
    # høy den er. Kjøkkenmaskinen er langt høyere enn et klapp — men den løfter
    # støygulvet, og et klapp er en flanke mot et gulv som ikke rakk å følge
    # etter. Hadde vi målt absolutt volum, ville maskinen bladd gjennom hele
    # planen.
    r136 = page.evaluate("""() => {
      const nullstill=()=>{ KLAPP.gulv=0.01; KLAPP.forrige=0; KLAPP.sisteFlanke=0; KLAPP.kandidat=null; };
      // Mater nivåer inn i beslutningen med simulert klokke.
      const kjør=(nivåer, start)=>{ let t=start, n=0;
        for(const r of nivåer){ if(klappVurder(r, t)) n++; t+=20; }
        return n; };

      // Ett klapp: stille rom, én skarp topp, rask etterklang.
      nullstill();
      const stille=Array(40).fill(0.004);
      const klapp=[0.55,0.30,0.14,0.06,0.02];
      const ettKlapp=kjør([...stille,...klapp,...stille], 100000);

      // Kjøkkenmaskin: JEVNT høyt, mye høyere enn klappet over.
      nullstill();
      const maskin=Array(120).fill(0.42);
      const maskinKlapper=kjør([...stille,...maskin], 200000);

      // Klapp OPPÅ en gående maskin skal fortsatt telle — det er hele poenget
      // med å måle forhold: gulvet ligger på 0,42, klappet stikker over.
      nullstill();
      const klappIMaskin=kjør([...stille,...maskin,...[3.0,1.6,0.7,0.42,0.42],
                               ...Array(40).fill(0.42)], 300000);

      // Etterklangen av ett klapp er ikke et nytt klapp.
      nullstill();
      const ekko=kjør([...stille,0.55,0.50,0.45,0.40,0.30,0.20,...stille], 400000);

      // Stille rom: forholdet alene skal ikke holde. Uten det absolutte gulvet
      // ville en knirkende dør vært et klapp.
      nullstill();
      const knirk=kjør([...Array(60).fill(0.001),0.02,0.01,...stille], 500000);

      // Helt stille rom om natta: gulvet synker mot null, og da får selv en
      // skuff som lukkes forsiktig et enormt FORHOLD til gulvet. Det er her
      // det absolutte minimumet er den eneste vakten som står igjen.
      nullstill();
      const dødstille=Array(200).fill(0.0002);
      const skuff=kjør([...dødstille,0.02,0.008,0.002,...dødstille], 600000);

      nullstill();
      return {ettKlapp, maskinKlapper, klappIMaskin, ekko, knirk, skuff,
              stilleRomTrengerVolum: skuff===0,
              ettKlappTelles: ettKlapp===1,
              jevnStøyTierHelt: maskinKlapper===0,
              klappOverStøyTelles: klappIMaskin===1,
              etterklangTellesIkke: ekko===1,
              småLyderTellesIkke: knirk===0};
    }""")
    ok136 = all(r136.get(k) for k in
                ['ettKlappTelles', 'jevnStøyTierHelt', 'klappOverStøyTelles',
                 'etterklangTellesIkke', 'småLyderTellesIkke',
                 'stilleRomTrengerVolum'])
    results.append(('clap_threshold_survives_a_running_mixer', ok136, r136))

    # v0.768: førstegangsforklaringen. Meldt ønske var en advarsel ved OPPSTART
    # av appen. Den ligger bevisst ikke der: kamera og mikrofon er av hver
    # eneste gang appen åpnes (ingen av dem lagres), så en advarsel om noe som
    # er avslått lærer folk å trykke bort advarsler. Riktig øyeblikk er når man
    # faktisk ber om sensoren — og da kommer systemdialogen rett etter uansett.
    #
    # Kravene: forklaringen må komme FØR sensoren starter, et nei må bety at
    # ingenting starter, og et ja må huskes så den ikke maser hver gang.
    r137 = page.evaluate("""async () => {
      const ekteConfirm=window.confirm, ekteGUM=navigator.mediaDevices.getUserMedia;
      let spurt=0, spørsmål='';
      let gumKalt=0;
      navigator.mediaDevices.getUserMedia=async ()=>{ gumKalt++; throw new Error('nei'); };
      try{ localStorage.removeItem('pizzaSensorInfo'); }catch(e){}
      window._planChosen=true; setLayout('mob');
      if(!(window._steps||[]).length) window._steps=stepsForAnchor(new Date(2027,2,3,10,0));
      openFocus();

      // Nei takk: ingenting skal starte.
      window.confirm=t=>{ spurt++; spørsmål=t; return false; };
      await vinkToggle();
      const nei={spurt, gumKalt, huket:localStorage.getItem('pizzaSensorInfo')};

      // Ja: sensoren forsøkes startet, og valget huskes.
      window.alert=()=>{};
      window.confirm=t=>{ spurt++; return true; };
      await vinkToggle();
      const ja={spurt, gumKalt, huket:localStorage.getItem('pizzaSensorInfo')};

      // Andre gang: ikke spurt på nytt.
      await vinkToggle();
      const igjen={spurt, gumKalt};

      closeFocus();
      window.confirm=ekteConfirm; navigator.mediaDevices.getUserMedia=ekteGUM;
      try{ localStorage.setItem('pizzaSensorInfo','1'); }catch(e){}
      return {
        spørOmSamtykke: nei.spurt===1,
        neiStarterIngenting: nei.gumKalt===0 && !VINK.på,
        neiHuskesIkke: nei.huket!=='1',
        jaStarter: ja.gumKalt===1 && ja.huket==='1',
        spørIkkeIgjen: igjen.spurt===2 && igjen.gumKalt===2,
        sierAtIngentingSendes: /sendes noe sted|sent anywhere/.test(spørsmål),
        sierAtDetErAvVedStart: /av hver gang|off every time/.test(spørsmål)
      };
    }""")
    ok137 = all(r137.get(k) for k in
                ['spørOmSamtykke', 'neiStarterIngenting', 'neiHuskesIkke', 'jaStarter',
                 'spørIkkeIgjen', 'sierAtIngentingSendes', 'sierAtDetErAvVedStart'])
    results.append(('sensor_consent_is_asked_once_at_the_moment_it_matters', ok137, r137))

    # v0.768: klapp gjennom HELE stien — ekte AudioContext, ekte MediaStream,
    # ekte analysernode. Terskeltesten over mater nivåer rett inn i beslutningen
    # og var blind for en ekte feil: sperren telte fra BEKREFTELSEN i stedet for
    # fra klappet, så den reelle dødtiden ble 150+120 = 270 ms. Et naturlig
    # dobbeltklapp ligger rundt 260, så andre klapp ble spist og «to klapp =
    # forrige» ble to ganger «neste». Bare integrasjonen så det.
    r138 = page.evaluate("""async () => {
      const AC=window.AudioContext||window.webkitAudioContext;
      if(!AC) return {hopper:true};
      try{ localStorage.setItem('pizzaSensorInfo','1'); }catch(e){}
      window._planChosen=true; setLayout('mob');
      if(!(window._steps||[]).length) window._steps=stepsForAnchor(new Date(2027,2,3,10,0));
      openFocus();
      const ac=new AC();
      const dest=ac.createMediaStreamDestination();
      const gain=ac.createGain(); gain.gain.value=0; gain.connect(dest);
      const buf=ac.createBuffer(1, ac.sampleRate*2, ac.sampleRate);
      const d=buf.getChannelData(0);
      for(let i=0;i<d.length;i++) d[i]=Math.random()*2-1;
      const src=ac.createBufferSource(); src.buffer=buf; src.loop=true;
      src.connect(gain); src.start();
      if(ac.state==='suspended'){ try{ await ac.resume(); }catch(e){} }

      const startet=klappStart(dest.stream);
      await new Promise(r=>setTimeout(r,400));
      const logg=[]; const ekte=window.klappUtløst;
      window.klappUtløst=x=>logg.push(x);
      // Kort burst med rask utklang — formen på et klapp.
      const klapp=async ()=>{ gain.gain.setValueAtTime(0.9, ac.currentTime);
        gain.gain.setTargetAtTime(0, ac.currentTime+0.03, 0.02);
        await new Promise(r=>setTimeout(r,260)); };

      await klapp();
      await new Promise(r=>setTimeout(r,700));
      const ett=logg.slice();
      await klapp(); await klapp();        // ~260 ms mellom — et vanlig dobbeltklapp
      await new Promise(r=>setTimeout(r,700));
      const to=logg.slice(ett.length);

      // Å tømme feltene er ikke nok — mikrofonsporet må faktisk STOPPES,
      // ellers står opptaksindikatoren på telefonen og lyser videre.
      const spor=KLAPP.strøm?KLAPP.strøm.getTracks():[];
      klappStopp();
      const stoppet = KLAPP.timer===null && !KLAPP.ctx && !KLAPP.strøm && !KLAPP.på
                   && spor.length>0 && spor.every(t=>t.readyState==='ended');
      window.klappUtløst=ekte; closeFocus();
      try{ ac.close(); }catch(e){}
      return {startet, ett, to, stoppet,
              ettKlappGirNeste: ett.length===1 && ett[0]==='neste',
              toKlappGirForrige: to.length===1 && to[0]==='forrige',
              slipperMikrofonen: stoppet};
    }""")
    if r138.get('hopper'):
        results.append(('clap_end_to_end_through_real_audio', True, {'hoppet over': 'ingen AudioContext'}))
    else:
        ok138 = all(r138.get(k) for k in
                    ['startet', 'ettKlappGirNeste', 'toKlappGirForrige', 'slipperMikrofonen'])
        results.append(('clap_end_to_end_through_real_audio', ok138, r138))


# v0.837: RENT KUTT — ingen test flyttet eller omdøpt, kun et nytt kuttpunkt
# (samme disiplin som gruppene selv, v0.789). andre halvdel av vinkedelen + smartplan-halen (~10 s).
# Segmentet starter fra DEF som alle andre (reset i run_behavioral_tests),
# og kan dermed shardes alene i parallellkjøringen.
def _atferd_6c(page, results):

    # v0.769: to akser. Sideveis blar mellom steg, opp/ned ruller i stegteksten
    # — et langt steg får ikke plass på skjermen, og da hjelper det lite å
    # kunne bla videre uten å kunne lese ferdig.
    #
    # Det farlige med to akser er at ALT plutselig betyr noe. En skrå bevegelse
    # ville blitt en tilfeldig av fire handlinger. Derfor må den ene aksen være
    # tydelig størst (1,3×), ellers gjør vi ingenting — det er bedre å ikke
    # svare enn å gjette feil.
    #
    # Kravene: loddrett ruller UTEN å bytte steg, vannrett bytter steg UTEN å
    # rulle, og diagonalen gjør ingen av delene.
    r139 = page.evaluate("""async () => {
      try{ localStorage.setItem('pizzaSensorInfo','1'); }catch(e){}
      window._lang='no'; window._planChosen=true; setLayout('mob');
      if(!(window._steps||[]).length) window._steps=stepsForAnchor(new Date(2027,2,3,10,0));
      const c=document.createElement('canvas'); c.width=320; c.height=240;
      const g=c.getContext('2d'); let hx=null, hy=120;
      const tegn=()=>{ g.fillStyle='#eee'; g.fillRect(0,0,320,240);
        if(hx!==null){ g.fillStyle='#111'; g.fillRect(hx-45,hy-40,90,80); } };
      tegn();
      openFocus();
      // Finn et steg som faktisk KAN rulle, ellers tester vi ingenting.
      let sc=null;
      for(let i=0;i<(window._steps||[]).length;i++){
        focusGoto(i);
        sc=document.getElementById('focus-scroll');
        if(sc && sc.scrollHeight > sc.clientHeight+60) break;
      }
      const kanRulle = sc && sc.scrollHeight > sc.clientHeight+60;
      vinkStart(c.captureStream(30));
      await new Promise(r=>setTimeout(r,400));
      // Sveipet må ligge godt INNENFOR VINK_VINDU (700 ms), ikke på kanten av
      // det. 15 bilder à 45 ms = 630 ms lå 70 ms fra grensa, og et forsinket
      // bilde rullet det eldste punktet ut av vinduet — da målte reisen for
      // kort og vinket forsvant. Testen var flaky av den grunn alene. 11 à 35 ms
      // = 385 ms tester det samme med margin.
      const sveip=async (x0,y0,x1,y1)=>{
        for(let i=0;i<=10;i++){ hx=x0+(x1-x0)*i/10; hy=y0+(y1-y0)*i/10; tegn();
          await new Promise(r=>setTimeout(r,35)); }
        hx=null; tegn(); await new Promise(r=>setTimeout(r,500));
        await new Promise(r=>setTimeout(r,900));
      };

      const s0={t:sc.scrollTop, i:window._focusIdx};
      await sveip(160,50,160,210);                    // rett ned
      const s1={t:sc.scrollTop, i:window._focusIdx};
      await sveip(160,210,160,50);                    // rett opp
      const s2={t:sc.scrollTop, i:window._focusIdx};
      await sveip(290,120,30,120);                    // rett sideveis
      const s3={t:sc.scrollTop, i:window._focusIdx};
      await sveip(40,40,280,200);                     // diagonal — 45 grader
      const s4={t:sc.scrollTop, i:window._focusIdx};

      vinkStopp(); closeFocus();
      return {kanRulle, s0, s1, s2, s3, s4,
              nedRuller: s1.t > s0.t + 40 && s1.i === s0.i,
              oppRullerTilbake: s2.t < s1.t - 40 && s2.i === s1.i,
              // Krevde tidligere at rullingen sto stille over stegbyttet. Det
              // motsier v0.770, som med vilje nullstiller rullingen når du
              // bytter STEG — det er en ny tekst å begynne på. Sjekken bestod
              // bare fordi opp-vinket like før hadde rullet oss til 0; gikk
              // opp-vinket tapt, feilet den uten at noe var galt med sideveis.
              // Hvor rullingen havner ved stegbytte er r140 sitt ansvar.
              sideveisBlarSteg: s3.i === s2.i + 1,
              diagonalGjørIngenting: s4.i === s3.i && Math.abs(s4.t - s3.t) < 5};
    }""")
    ok139 = all(r139.get(k) for k in
                ['kanRulle', 'nedRuller', 'oppRullerTilbake',
                 'sideveisBlarSteg', 'diagonalGjørIngenting'])
    results.append(('wave_scrolls_vertically_and_flips_horizontally', ok139, r139))

    # v0.770: rullingen i Fokus hoppet til toppen hver gang du haket av et
    # understeg. renderFocus() gjorde `body.scrollTop=0` ubetinget, og den
    # kalles av ALT som endrer noe i panelet — avhaking, vink av/på, klapp
    # av/på. Å krysse av punkt fire i en lang liste kastet deg til toppen, og du
    # måtte rulle ned igjen for å finne punkt fem.
    #
    # Fiksen må ikke gå for langt andre veien: et NYTT steg er en ny tekst, og
    # den skal starte øverst. Begge halvdelene testes, ellers har vi byttet én
    # irritasjon mot en verre.
    r140 = page.evaluate("""async () => {
      window._lang='no'; window._planChosen=true; setLayout('mob');
      if(!(window._steps||[]).length) window._steps=stepsForAnchor(new Date(2027,2,3,10,0));
      const vent=()=>new Promise(r=>setTimeout(r,120));
      mobShowTab('plan'); mobGen(); await vent();
      openFocus();
      // Finn et steg med understeg OG nok tekst til å kunne rulle.
      let sc=null, idx=-1;
      for(let i=0;i<(window._steps||[]).length;i++){
        focusGoto(i); await vent();
        sc=document.getElementById('focus-scroll');
        const s=(window._steps||[])[i];
        if(sc && sc.scrollHeight>sc.clientHeight+60 && s.substeps && s.substeps.length){ idx=i; break; }
      }
      if(idx<0){ closeFocus(); return {ingenEgnetSteg:true}; }

      const maks=sc.scrollHeight-sc.clientHeight;
      const mål=Math.round(maks*0.6);
      sc.scrollTop=mål; await vent();
      const før=document.getElementById('focus-scroll').scrollTop;

      focusToggleSubstep(0); await vent();
      const etterAvhaking=document.getElementById('focus-scroll').scrollTop;

      // Vink av/på tegner også panelet på nytt — samme krav.
      await vinkToggle(); await vent();
      const etterBryter=document.getElementById('focus-scroll').scrollTop;
      if(VINK.på) vinkStopp();

      // Nytt steg SKAL starte øverst.
      document.getElementById('focus-scroll').scrollTop=mål; await vent();
      focusGoto(idx+1); await vent();
      const etterNyttSteg=document.getElementById('focus-scroll').scrollTop;

      closeFocus();
      return {idx, før, etterAvhaking, etterBryter, etterNyttSteg,
              beholderPlassVedAvhaking: Math.abs(etterAvhaking-før) < 12,
              beholderPlassVedBryter: Math.abs(etterBryter-før) < 12,
              nyttStegStarterØverst: etterNyttSteg < 5};
    }""")
    if r140.get('ingenEgnetSteg'):
        results.append(('focus_keeps_your_place_when_ticking_substeps', False,
                        {'feil': 'fant ikke et steg med understeg og rullbar tekst'}))
    else:
        ok140 = all(r140.get(k) for k in
                    ['beholderPlassVedAvhaking', 'beholderPlassVedBryter',
                     'nyttStegStarterØverst'])
        results.append(('focus_keeps_your_place_when_ticking_substeps', ok140, r140))

    # v0.771: brukertesting viste at folk ikke kjente igjen Smart-plan-treffene
    # som oppskrifter. Diagnosen var ikke at knappen er utydelig — det STO ingen
    # oppskrift i svaret. Kortene ga metode og timer: «Biga ~48t» tre ganger,
    # uten mel, vann, salt, gjær, emnevekt eller pizzatype.
    #
    # Målt over de fire toppkandidatene: type, antall, emnevekt, mel, vann,
    # hydrering og salt er IDENTISKE. Bare gjæren varierer. Derfor står
    # oppskriften ÉN gang over kortene, og gjæren på hvert kort.
    #
    # Og hintet nederst påsto blindt «alternativene over gir mer smak». Det er
    # bare sant når de er lengre enn vinneren — og vinneren er ofte den lengste,
    # så teksten sto rett under tre kort merket «raskere». En motsigelse som
    # oppsto først da kortene begynte å si retningen sin.
    r141 = page.evaluate("""() => {
      const saved={...S};
      window._lang='no'; window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
      S.oven='pizza'; S.gjaer='torr'; _q10Memo={k:null,v:null};
      const boks=document.createElement('div');
      boks.id='test-beta-res'; boks.style.cssText='position:fixed;left:-9999px;width:360px';
      document.body.appendChild(boks);
      const anchor=new Date(2027,2,6,18,0);
      renderResultBlock('test-beta-res', fDT(anchor), anchor.toISOString());
      const h=boks.innerHTML, t=boks.innerText;
      const res=searchAllMethods(anchor);
      const top=res[0];
      const d=betaDeig(top.snapshot);

      // Oppskriften må stå der, med ekte tall fra recipeFor()/pc().
      const harType = t.includes(d.navn);
      const harEmner = t.includes('à '+d.perEmne+'g') && t.includes(String(d.antall));
      const harMel = t.includes(d.mel+'g') && t.includes(d.vann+'g')
                  && t.includes(d.hydro+'%') && t.includes(d.salt+'g');
      // Gjæren skiller kortene, så den må stå PÅ dem. v0.774: kortene er ikke
      // lenger topp 3 — les samme utvalg som render bruker.
      const gjaerPerKort = betaKortUtvalg(res).every(c=>t.includes(betaDeig(c.snapshot).gjaer));
      // Knappen sier hvor du havner.
      const knappSierHvor = /Åpne planen/.test(t) && !/Bruk denne/.test(t);
      // Hintet må ikke motsi kortene. MÅ leses fra hvert sitt element: leser man
      // begge fra samme innerText, gjør hintets egen «mer smak» kort-sjekken
      // sann, og motsigelsen blir usynlig for testen.
      const kortTekst=[...boks.querySelectorAll('.beta-sub')].map(e=>e.textContent).join(' ');
      const hintEl=[...boks.querySelectorAll('div')].find(e=>/^💡/.test(e.textContent||''));
      const hintTekst=hintEl?hintEl.textContent:'';
      const kortSierRaskere = /raskere/.test(kortTekst);
      const kortSierMerSmak = /mer smak/.test(kortTekst);
      const hintSierMerSmak = /lengre tid og gir mer smak/.test(hintTekst);
      const hintSierRaskere = /Alternativene over er raskere/.test(hintTekst);
      const hintMotsierIkke = !(kortSierRaskere && !kortSierMerSmak && hintSierMerSmak)
                           && !(kortSierMerSmak && !kortSierRaskere && hintSierRaskere);

      // v0.772: «Åpne planen er også grå». Vinneren skal ha fullt aksentfyll, og
      // alternativene et dempet fyll — ikke gjennomsiktig. En omriss-knapp på
      // krem leses som tom, ikke som «nummer to».
      const knapper=[...boks.querySelectorAll('.beta-use')];
      const bgAv=e=>getComputedStyle(e).backgroundColor;
      const gjennomsiktig=s=>/rgba\\(.*,\\s*0\\)$/.test(s);
      const aksent=getComputedStyle(document.body).getPropertyValue('--forno-accent').trim();
      const somRgb=h=>{const n=parseInt(h.slice(1),16);return `rgb(${n>>16}, ${(n>>8)&255}, ${n&255})`;};
      const vinnerFylt = knapper.length>0 && bgAv(knapper[0])===somRgb(aksent);
      const altHarFyll = knapper.slice(1).length>0
                      && knapper.slice(1).every(e=>!gjennomsiktig(bgAv(e)));
      const altIkkeSammeSomVinner = knapper.slice(1).every(e=>bgAv(e)!==somRgb(aksent));
      // MÅ leses før boks.remove(): getComputedStyle på et løsrevet element gir
      // tom streng, og feilutskriften ville blitt ['','',''] uansett årsak.
      const knappBg = knapper.map(bgAv);

      boks.remove();
      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {harType, harEmner, harMel, gjaerPerKort, knappSierHvor, hintMotsierIkke,
              fasit:d, kortSierRaskere, kortSierMerSmak, hintSierMerSmak,
              hintSierRaskere, fantHint:!!hintEl,
              vinnerFylt, altHarFyll, altIkkeSammeSomVinner, knappBg};
    }""")
    ok141 = all(r141.get(k) for k in
                ['harType', 'harEmner', 'harMel', 'gjaerPerKort', 'knappSierHvor',
                 'hintMotsierIkke', 'fantHint',
                 'vinnerFylt', 'altHarFyll', 'altIkkeSammeSomVinner'])
    results.append(('smartplan_result_reads_as_a_real_recipe', ok141, r141))

    # v0.771 (F31): «inne på Smart-plan og metoder du blir tilbudt så hopper den
    # til toppen ved hver endring». Målt til 482 px opp. Årsaken var ikke en
    # gjenoppbygging som nullstiller rullingen — det var et BEVISST
    # scrollIntoView i runBetaSearch(), og resultatblokka ligger OVER metodelista.
    #
    # Begge halvdelene må testes, og det er hele poenget: en test som bare
    # sjekker at rullingen står stille, ville blitt bestått av å fjerne
    # oppdateringen helt. Derfor slås en metode av som faktisk er blant treffene,
    # og treffene må ha endret seg etterpå.
    r142 = page.evaluate("""async () => {
      const _saved=localStorage.getItem('pizzaBetaMethods'), _lang=window._lang;
      const vent=()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob'); mobShowTab('beta');
        _betaMethods=null; try{localStorage.removeItem('pizzaBetaMethods');}catch(e){}
        renderBetaMethodFilter();
        // Langt anker så alle metoder er gjennomførbare og filteret ikke slappes.
        const d=new Date(Date.now()+140*3600000); d.setHours(18,0,0,0);
        const inp=document.getElementById('mob-beta-when');
        if(inp){ inp.value=fDT(d); inp.dataset.iso=d.toISOString(); }
        runBetaSearch(); await vent();
        const res=document.getElementById('mob-beta-result');
        const førHTML=res.innerHTML;
        if(!førHTML.trim()) return {ingenTreff:true};
        // v0.774 forankret rullingen her: metodefilteret sto NEDENFOR
        // resultatblokka i denne skjermen, og naar blokka skiftet hoeyde gled
        // bryteren du nettopp trykket i, ut av syne. v0.799 flyttet filteret ut
        // av Smart-plan - da finnes det ingen posisjon aa bevare, og baade
        // forankringen og maalingen av den er borte. Det som staar igjen er den
        // ANDRE halvdelen, og den er fortsatt hele poenget: endrer du filteret,
        // skal treffene regnes om og blinke.
        await vent();
        // Slå av en metode som ER blant treffene — ellers kan resultatet være
        // uendret av gode grunner, og «regnet på nytt» blir umulig å skille
        // fra «gjorde ingenting».
        const vinner=searchAllMethods(new Date(d))[0].snapshot.method;
        toggleBetaMethod(vinner);
        // Blinket settes synkront og fjernes i neste rAF — det må leses NÅ.
        const blink=document.getElementById('mob-beta-result').style.boxShadow;
        // scrollIntoView er `behavior:'smooth'` — animert. Leser man posisjonen
        // etter to rAF, har den ikke rukket å flytte seg ennå, og testen ville
        // bestått selv med fiksen reversert. Vent til rullingen har roet seg.
        await new Promise(r=>setTimeout(r,900));
        const etterHTML=document.getElementById('mob-beta-result').innerHTML;
        // «Mania-poolish» inneholder «poolish» — fjern Mania-navnene før vi
        // spør om Poolish forsvant, ellers slår sjekken feil ut av seg selv.
        const rens=etterHTML.replace(/Mania-?[Pp]oolish|Mania/g,'');
        const merket=rens.includes(METHODS[vinner].no) || rens.includes(METHODS[vinner].noShort);
        return {regnetPåNytt: etterHTML!==førHTML, vinnerBorte: !merket, vinner,
                filteretErUte: !document.querySelector('#mob-beta #mob-beta-methods-rows'),
                blink, blinker: !!blink && blink!=='none' && !/transparent/.test(blink)};
      } finally {
        window._lang=_lang; _betaMethods=null;
        if(_saved===null){ try{localStorage.removeItem('pizzaBetaMethods');}catch(e){} }
        else { try{localStorage.setItem('pizzaBetaMethods',_saved);}catch(e){} }
        try{ renderBetaMethodFilter(); }catch(e){}
      }
    }""")
    if r142.get('ingenTreff'):
        ok142 = False
    else:
        ok142 = all(r142.get(k) for k in
                    ['regnetPåNytt', 'vinnerBorte', 'blinker', 'filteretErUte'])
    results.append(('smartplan_recomputes_and_blinks_when_the_filter_changes', ok142, r142))

    # v0.773: «772 fortsatt grå». Knappen VAR oransje — bak body.pre-interact
    # sitt 85 % gråskala-slør over alle .mob-content. Sløret løftes bare av
    # interaksjon i .sb eller #mob-settings, så for en Smart-plan-først-bruker
    # var det uløftbart: selv «Åpne planen →» lot hele appen stå i grått.
    #
    # LÆRDOM SOM ER SELVE TESTEN: getComputedStyle(btn).backgroundColor ser
    # TVERS GJENNOM et filter på en forelder — det var sånn både r43 og min
    # første måling sa «oransje» mens skjermen viste taupe. Derfor sjekkes
    # forfedrekjeden, ikke elementets egen farge.
    r143 = page.evaluate("""async () => {
      const hadde=document.body.classList.contains('pre-interact');
      // Fanebyttet har en kort settling-fase der hele .mob-screen har opacity 0.
      // Den er ikke sløret — vent den ut, ellers måler vi overgangen.
      const rolig=async el=>{ for(let i=0;i<40;i++){
        if(!el.classList.contains('settling') && parseFloat(getComputedStyle(el).opacity)===1) return;
        await new Promise(r=>setTimeout(r,50)); } };
      const slørOver=el=>{ let n=el;
        while(n && n!==document.documentElement){
          const s=getComputedStyle(n);
          if(s.filter!=='none' || parseFloat(s.opacity)<1) return (n.id||n.className)+': '+s.filter;
          n=n.parentElement; }
        return null; };
      try{
        window._lang='no'; setLayout('mob');
        document.body.classList.add('pre-interact');
        mobShowTab('beta'); await rolig(document.getElementById('mob-beta'));
        const btn=document.getElementById('mob-beta-search-btn');
        const betaUtenSlør = slørOver(btn)===null;
        // Sløret skal LEVE videre andre steder — ellers består «fjern hele
        // sløret»-mutasjonen. Planlegging-fanen er referansen.
        mobShowTab('settings'); await rolig(document.getElementById('mob-settings'));
        const planInnhold=document.querySelector('#mob-settings .mob-content')
                       || document.querySelector('.mob-content');
        const planFortsattSlørt = planInnhold ? slørOver(planInnhold)!==null : null;
        // Klikk INNE i Smart-plan løfter sløret for hele appen. Ikke på
        // søkeknappen — den ville startet et ekte søk som bivirkning.
        mobShowTab('beta');
        document.getElementById('mob-beta')
          .dispatchEvent(new MouseEvent('click',{bubbles:true}));
        const løftetAvBeta = !document.body.classList.contains('pre-interact');
        return {betaUtenSlør, planFortsattSlørt, løftetAvBeta};
      } finally {
        document.body.classList.toggle('pre-interact', hadde);
      }
    }""")
    ok143 = (r143.get('betaUtenSlør') is True
             and r143.get('planFortsattSlørt') is True
             and r143.get('løftetAvBeta') is True)
    results.append(('smartplan_is_never_greyed_and_using_it_lifts_the_veil', ok143, r143))

    # v0.776: varselet tilbød to like oransje knapper og kalte dem utveier. Målt
    # på et poolish-oppsett med Caputo Doppio Zero (tåler 6–24t):
    #
    #   valg               konflikt  natt  gjæring  over melet  gjær
    #   ingenting                 4     4      41t        +17t   0,74g
    #   «Flytt til …»             0     0      37t        +13t   1,35g
    #   kjøleskapspause           1     0      41t        +17t   0,74g
    #
    # Ingen av dem får deigen innenfor melet — problemet er ikke løsbart, bare
    # forflyttbart. Og «Flytt til …» øker gjæren 82 % mens knappen bare snakker
    # om klokkeslett: du tror du flytter en tid, du endrer oppskriften.
    # leverEscape() ser kun på tidskonflikter, så den kan love «planen går opp»
    # mens mel og deig blir verre.
    #
    # Fire krav, og de tre siste er hver sin klasse som kan ryke stille:
    #  1) hvert prisbart valg har prislinjer
    #  2) gjærendringen STÅR der når den skjer (den skjulte kostnaden)
    #  3) melet nevnes når ingen av valgene løser det (nattvarselet visste
    #     ellers ingenting om melvarselet)
    #  4) ordlyden passer varseltypen — samme kort brukes for natt OG for
    #     pizzatid, så en linje som alltid sier «om natta» lyver på halvparten
    # FAST anker i `end`-modus. Første utkast satte mob-sd/mob-st og brukte
    # mode='start' — men mobGetAnchor('s') returnerer ALLTID new Date() og ser
    # aldri på feltene. Testene var dermed bundet til veggklokka: de bestod
    # kl. 07 og feilet kl. 08 samme morgen. Nøyaktig samme felle som r120 gikk i
    # (v0.753, pinnet i v0.761) — bare mode='end' leser faktisk datofeltene.
    # Konfigurasjonen SØKES fram i stedet for å hardkodes, så testen ikke ryker
    # av en kalibreringsendring som flytter hvilke timer som kolliderer.
    r144b = page.evaluate("""() => {
      const saved={...S}, _wsa=window._warnShowAll, _steps0=window._steps;
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob');
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
        S.gjaer='torr'; S.oven='pizza'; S.method='poolish'; S.mode='end';
        S.meltype='doppio_zero'; S.poolishCold=false; S.poolishPauseH=0;
        const ed=document.getElementById('mob-ed'), et=document.getElementById('mob-et');
        if(!ed||!et) return {ingenFelter:true};
        window._warnShowAll=true;
        // Let etter et oppsett der kortet tilbyr BEGGE prisbare valgene.
        // Klokkeslettet MÅ være med i søket — det er den aksen som avgjør om et
        // steg lander i natta eller utenfor pizzatiden i det hele tatt.
        let h='', funnet=null, sett=0, medVarsel=0;
        for(const time of [12,14,16,17,18,19,20,21]){
          for(const ph of [12,13,14,15,16]){
            for(const cold of [24,30,36,42,48]){
              ed.value=fd(new Date(2027,2,20,time,0));
              et.value=String(time).padStart(2,'0')+':00';
              S.poolishH=ph; S.cold=cold; S.poolishPauseH=0; _q10Memo={k:null,v:null};
              sett++;
              // AVGJØRENDE: activeStepTimeWarningHTML() leser window._steps —
              // den globalt rendrede planen — ikke ankeret. Uten denne linja
              // varsler den om planen som lå der ved sideinnlasting, bygget fra
              // veggklokka. Det var den EGENTLIGE årsaken til at testen bestod
              // kl. 07 og feilet kl. 08; å pinne ankeret alene holdt ikke.
              try{ window._steps=stepsForAnchor(mobGetAnchor('e')); }catch(e){ continue; }
              const kandidat=activeStepTimeWarningHTML();
              if(!kandidat) continue;
              medVarsel++;
              if(!/Flytt til/.test(kandidat) || !/Kjøleskapspause/.test(kandidat)) continue;
              h=kandidat; funnet={time,ph,cold}; break;
            }
            if(funnet) break;
          }
          if(funnet) break;
        }
        if(!funnet) return {fantIkkeOppsett:true, sett, medVarsel};
        const d=document.createElement('div'); d.innerHTML=h;
        const t=d.innerText;
        const knapper=[...d.querySelectorAll('button')].map(x=>x.textContent.trim());
        // Fasit hentes fra motoren, ikke skrevet inn i testen — da kan ikke
        // teksten og tallene gli fra hverandre.
        const anchor=mobGetAnchor('e');
        const nå=varselPris({});
        const esc=stepEscapePlan(
          (stepsForAnchor(anchor)||[]).find(s=>{
            if(s.passive && !s.needsPresence) return false;
            const at=new Date(s.at), hh=at.getHours();
            return hh>=23||hh<6||!inPizzatidWindow(hh,at.getMinutes(),at.getDay());
          }).title, anchor);
        const escP=esc?varselPris({[esc.field]:esc.value}):null;
        const pause=autoPoolishPause(true);
        const pauseP=pause>0?varselPris({poolishPauseH:pause}):null;

        return {funnet,
          // 1) prislinjer i det hele tatt
          harPris: /[+−=]/.test(t) && /Gjæren endres|Deigen er uendret/.test(t),
          // 2) den skjulte kostnaden står der, med motorens egne tall
          gjaerStår: !!escP && escP.gjaer!==nå.gjaer
                     && t.includes(`${nå.gjaer}g → ${escP.gjaer}g`),
          // 3) melet: ingen av valgene løser det → si det
          ingenLøserMel: !!escP && !!pauseP && escP.over>0 && pauseP.over>0,
          melNevnt: /Ingen av valgene løser alt/.test(t)
                 && t.includes('Caputo Doppio Zero'),
          // 4) ordlyd som passer varseltypen. Oppsettet søkes fram, så det kan
          // like gjerne bli et natt- som et pizzatid-varsel — kravet er at
          // teksten navngir det RIKTIGE, ikke at den alltid sier «om natta».
          varselType: /ikke har satt av til pizza/.test(t) ? 'pizzatid'
                    : /havner i natten/.test(t) ? 'natt' : 'ukjent',
          ordlydPasser: (/ikke har satt av til pizza/.test(t)
                          ? /pizzatiden din|innenfor tiden din/.test(t)
                          : /om natta|innenfor tiden din/.test(t)),
          // pausen skal ikke tilbys når ingen pauselengde hjelper
          pauseTilbudt: knapper.some(k=>/Kjøleskapspause/.test(k)),
          pauseBest: pause,
          fasit:{nå, escP, pauseP}
        };
      } finally { Object.assign(S,saved); window._warnShowAll=_wsa;
                  window._steps=_steps0; _q10Memo={k:null,v:null}; }
    }""")
    ok144b = (not r144b.get('fantIkkeOppsett') and not r144b.get('ingenFelter')
              and r144b.get('harPris') is True
              and r144b.get('gjaerStår') is True
              and r144b.get('ingenLøserMel') is True
              and r144b.get('melNevnt') is True
              and r144b.get('ordlydPasser') is True
              and r144b.get('varselType') != 'ukjent'
              and r144b.get('pauseTilbudt') is True)
    results.append(('warning_options_state_their_price_on_time_flour_and_dough',
                    ok144b, r144b))


def _atferd_7a(page, results):

    # v0.776: og pausen skal IKKE tilbys når ingen pauselengde forbedrer planen.
    # autoPoolishPause() valgte beste av [6,12,18] — 0 var ikke en kandidat, så
    # den satte alltid inn en pause. Brukt på en allerede løst plan gikk
    # konfliktene fra 0 til 4: knappen var en felle, ikke en utvei.
    # TO scenarier, med vilje. Første utkast hadde bare ett — der HJALP en pause
    # (autoPoolishPause(true) ga 18), så 0-grenen ble aldri kjørt og sjekkene
    # var sanne via en ELLER-gren. Testen bestod uten å teste fiksen.
    # Nå må funksjonen svare 0 der ingen pause hjelper OG >0 der en gjør det;
    # en implementasjon som alltid svarer det ene feiler på det andre.
    r144c = page.evaluate("""() => {
      const saved={...S};
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob');
        S.method='poolish'; S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22;
        S.fridgeC=3; S.gjaer='torr'; S.oven='pizza'; S.mode='end';
        S.poolishCold=false; S.poolishPauseH=0;
        const ed=document.getElementById('mob-ed'), et=document.getElementById('mob-et');
        if(!ed||!et) return {ingenFelter:true};
        // FAST anker: mobGetAnchor('s') ser aldri på feltene (den returnerer
        // alltid new Date()), så bare 'end'-modus gir en tid som står stille.
        const sett=(t,ph,cold)=>{ S.poolishH=ph; S.cold=cold; S.poolishPauseH=0;
          ed.value=fd(new Date(2027,2,20,t,0));
          et.value=String(t).padStart(2,'0')+':00';
          _q10Memo={k:null,v:null};
          return mobGetAnchor('e'); };
        const konf=a=>scorePizzatidWindows(stepsForAnchor(a));

        // A: en plan som ALLEREDE går opp. Da kan ingen pause forbedre noe.
        let A=null;
        for(const t of [12,14,16,17,18,19,20]) for(const ph of [12,13,14,15,16]) for(const cold of [24,30,36,42,48]){
          const a=sett(t,ph,cold);
          if(konf(a)===0){ A={t,ph,cold,a}; break; }
        }
        // B: en plan der en pause FAKTISK hjelper.
        let B=null;
        for(const t of [12,14,16,17,18,19,20]) for(const ph of [12,13,14,15,16]) for(const cold of [24,30,36,42,48]){
          const a=sett(t,ph,cold);
          const f=konf(a); if(!f) continue;
          const p=autoPoolishPause(false);
          S.poolishPauseH=p; const e=konf(a); S.poolishPauseH=0;
          if(e<f){ B={t,ph,cold,a,før:f,etter:e,p}; break; }
        }
        if(!A||!B) return {fantIkkeBegge:!!A+'/'+!!B};

        const aA=sett(A.t,A.ph,A.cold);
        const A_medNull=autoPoolishPause(true);
        const A_utenNull=autoPoolishPause(false);
        S.poolishPauseH=A_utenNull;
        const A_påtvunget=konf(aA);
        S.poolishPauseH=0;
        const A_før=konf(aA);

        const aB=sett(B.t,B.ph,B.cold);
        const B_medNull=autoPoolishPause(true);

        return {A:{...A, a:undefined, før:A_før, medNull:A_medNull,
                   utenNull:A_utenNull, påtvunget:A_påtvunget},
                B:{...B, a:undefined, medNull:B_medNull},
                // 0 MÅ vinne når planen alt går opp — kjernen i fiksen
                nullVinnerNårIngenPauseHjelper: A_medNull===0,
                // og påtvunget pause der er beviselig verre → 0 var riktig svar
                påtvungetErVerre: A_påtvunget>A_før,
                // men funksjonen skal ikke bare alltid svare 0
                pauseTilbysNårDenHjelper: B_medNull>0,
                // den manuelle bryteren gir fortsatt en EKTE pause
                manuellGirAlltidPause: A_utenNull>0};
      } finally { Object.assign(S,saved); _q10Memo={k:null,v:null}; }
    }""")
    ok144c = (r144c.get('nullVinnerNårIngenPauseHjelper') is True
              and r144c.get('påtvungetErVerre') is True
              and r144c.get('pauseTilbysNårDenHjelper') is True
              and r144c.get('manuellGirAlltidPause') is True)
    results.append(('cold_pause_is_only_offered_when_some_pause_actually_helps',
                    ok144c, r144c))

    # v0.777: Fra–til-forslagene var ren aritmetikk mot vinduskantene. Målt på
    # brukerens eget vindu (søn 10:30 → man 18:00, klokka søn 10:15):
    #   Biga  «Start lør 21:16 i stedet»  — I GÅR
    #   Poolish «Stek tir 02:26 i stedet» — pizza kl. halv tre om natta
    #   Hurtig «Start heller 10:30 — klar 02:50» — bytter én natt mot en annen
    # Tre regler nå: start-knappen må være FYSISK mulig (framtid), stek-knappen
    # snapper til brukerens eget klokkeslett første dag som rekker, og «Start
    # heller»-utveien viser bare plasseringer der både start og klar er utenfor
    # natta.
    #
    # Klokka FRYSES inne i testen (samme klasse-triks som tidstest-proben) —
    # dette er nøyaktig scenariet som avslørte at r144b/c var bundet til
    # veggklokka, så denne skal aldri få sjansen til å gjøre det samme.
    r145 = page.evaluate("""() => {
      const saved={...S}, D0=window.Date;
      const savedFilter=localStorage.getItem('pizzaBetaMethods');
      try{
        const FAST=new D0(2026,7,9,10,15).getTime(); const t0=D0.now();
        window.Date=class extends D0{
          constructor(...a){ if(!a.length) super(FAST+(D0.now()-t0)); else super(...a); }
          static now(){ return FAST+(D0.now()-t0); }
        };
        window._lang='no'; window._planChosen=true; setLayout('mob');
        _betaMethods=null; try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){}
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=18; S.fridgeC=3;
        S.gjaer='torr'; S.oven='pizza'; S.mode='end';
        S.winStart='2026-08-09T10:30';
        const wd=document.getElementById('mob-wd'), wt=document.getElementById('mob-wt');
        if(wd) wd.value='2026-08-09'; if(wt) wt.value='10:30';
        const ed=document.getElementById('mob-ed'), et=document.getElementById('mob-et');
        ed.value='2026-08-10'; et.value='18:00';
        renderWindowPicker();
        const host=document.getElementById('mob-winres');
        const t=host.innerText;
        // Alle tidspunkter i knappene, parset tilbake til Date via teksten:
        // «Start <b>dag dd. mmm kl. hh:mm</b>» — les rå datoer fra onclick i
        // stedet: applyWindowShiftStart(...,shift) → altStart=startAt−shift.
        const startAt=new Date(2026,7,9,10,30), bakeAt=new Date(2026,7,10,18,0);
        const nå=new Date();
        const startShifts=[...host.innerHTML.matchAll(/applyWindowShiftStart\\([^)]*,(\\d+)\\)/g)].map(m=>+m[1]);
        const bakeShifts=[...host.innerHTML.matchAll(/applyWindowShiftBake\\([^)]*,(\\d+)\\)/g)].map(m=>+m[1]);
        // R1: ingen start-knapp peker på fortida
        const startTider=startShifts.map(sh=>new Date(startAt.getTime()-sh*60000));
        const ingenIFortid=startTider.every(d=>d.getTime()>=nå.getTime());
        // …og de umulige sier det med ord i stedet
        const ærligTekst=/For sent å rekke ved å starte tidligere/.test(t);
        // R2: hver stek-knapp lander på brukerens eget klokkeslett, aldri natt
        const bakeTider=bakeShifts.map(sh=>new Date(bakeAt.getTime()+sh*60000));
        const stekPåEgetKlokkeslett=bakeTider.length>0
          && bakeTider.every(d=>d.getHours()===18 && d.getMinutes()===0);
        const stekAldriNatt=bakeTider.every(d=>!isNightHour(d.getHours()));
        // R3: «Start heller»-utveier lover ALDRI natt-klar deig. Starten kan
        // være natt bare når den ER vindusstarten — brukerens egen oppgitte
        // ledighet (v0.728-unntaket). Nattkortet fra brukerens skjermbilde
        // oppstår med metodefilteret PÅ (kveld/standard skjuler det ellers ved
        // å vinne med dagstart), så filteret settes som deres: hurtig, poolish
        // og biga. Flere vinduer prøves — kravet er at minst ett nattkort
        // finnes OG at hver utvei som tilbys består begge sjekkene.
        try{ localStorage.setItem('pizzaBetaMethods', JSON.stringify(
          {standard:false,poolish:true,biga:true,mania:false,hurtig:true,kveld:false})); }catch(e){}
        _betaMethods=null;
        // Temperaturen er avgjørende: brukerens skjermbilde sa «Kjølig kjøkken
        // (~18°C)», men det er VARIANTENS etikett (hurtig h=16), ikke rommet.
        // Fella — hurtig 16t20m, start 01:40, blind klar 02:50 — oppstår ved
        // S.temp=22. Ved 18° blir spannet 25t47m og starter på dagtid.
        let r3={fantNattkort:false, utveier:0, alleOk:true, prøvd:[]};
        for(const [wd2,wt2,bd,bt,tmp] of [
              ['2026-08-09','10:30','2026-08-10','18:00',22], // brukerens eget vindu → B-plassering
              ['2026-08-09','23:30','2026-08-10','18:00',18], // v0.728: natt-ledighet → vindusstart-unntaket
              ['2026-08-09','08:00','2026-08-10','20:00',22]]){
          S.temp=tmp; _q10Memo={k:null,v:null};
          if(wd){ wd.value=wd2; } if(wt){ wt.value=wt2; }
          S.winStart=wd2+'T'+wt2;
          ed.value=bd; et.value=bt;
          renderWindowPicker();
          const html=host.innerHTML;
          if(!/midt på natten/.test(host.innerText)) continue;
          r3.fantNattkort=true;
          const vs=new Date(wd2+'T'+wt2);
          for(const m of html.matchAll(/applyWindowCandidateEarly\\([^)]*?,(\\d+),(\\d+)\\)/g)){
            const span=+m[1], s=new Date(+m[2]), r=new Date(+m[2]+span*60000);
            r3.utveier++;
            const startOk=!isNightHour(s.getHours()) || Math.abs(s.getTime()-vs.getTime())<60000;
            const klarOk=!isNightHour(r.getHours());
            if(!(startOk&&klarOk)) r3.alleOk=false;
            r3.prøvd.push(`${wt2}→${bt}: start ${s.getHours()}:${String(s.getMinutes()).padStart(2,'0')} klar ${r.getHours()}:${String(r.getMinutes()).padStart(2,'0')} ${startOk&&klarOk?'ok':'BRUDD'}`);
          }
        }
        r3.alleUtenforNatta=r3.alleOk && r3.utveier>0;
        return {startKnapper:startShifts.length, ingenIFortid, ærligTekst,
                stekKnapper:bakeShifts.length, stekPåEgetKlokkeslett, stekAldriNatt,
                r3, tekstUtdrag:t.replace(/\\s+/g,' ').slice(0,200)};
      } finally {
        window.Date=D0; Object.assign(S,saved); S.winStart=null;
        _betaMethods=null;
        if(savedFilter===null){ try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){} }
        else { try{ localStorage.setItem('pizzaBetaMethods',savedFilter); }catch(e){} }
        _q10Memo={k:null,v:null};
      }
    }""")
    ok145 = (r145.get('ingenIFortid') is True
             and r145.get('ærligTekst') is True
             and r145.get('stekPåEgetKlokkeslett') is True
             and r145.get('stekAldriNatt') is True
             and r145.get('r3',{}).get('fantNattkort') is True
             and r145.get('r3',{}).get('alleUtenforNatta') is True)
    results.append(('window_suggestions_are_humanly_possible_not_just_arithmetically',
                    ok145, r145))

    # v0.778: «Fikk nattforslag på samme scenario … og da jeg klikket på
    # hurtigdeig kommer det inne på tidsplanen at hurtigdeig er dårlig bruk av
    # tiden.» To feil:
    #  (A) v0.777 fikset utveiene, men kortets HOVEDFORSLAG var fortsatt
    #      «Oppstart 01:40 🌙» — den menneskelige plasseringen sto som stiplet
    #      boks under. Nå leder den menneskelige; natt-varianten er sekundæren.
    #  (B+C) velgeren sa nøytralt «38t 40m ubrukt» og tilbød «Bruk denne» —
    #      hvorpå tidsplanens metodevarsel skjente «går til spille» og anbefalte
    #      Langtidsdeig, en ANNEN metode enn velgerens egen vinner. To dommere,
    #      to dommer. Nå priser kortet slakket med varselets egne ord og peker
    #      på velgerens vinner (B), og varselet tier i Fra–til-modus (C).
    r146 = page.evaluate("""() => {
      const saved={...S}, D0=window.Date;
      const savedFilter=localStorage.getItem('pizzaBetaMethods');
      try{
        const FAST=new D0(2026,7,9,10,15).getTime(); const t0=D0.now();
        window.Date=class extends D0{
          constructor(...a){ if(!a.length) super(FAST+(D0.now()-t0)); else super(...a); }
          static now(){ return FAST+(D0.now()-t0); }
        };
        window._lang='no'; window._planChosen=true; setLayout('mob');
        try{ localStorage.setItem('pizzaBetaMethods', JSON.stringify(
          {standard:false,poolish:true,biga:true,mania:false,hurtig:true,kveld:false})); }catch(e){}
        _betaMethods=null;
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
        S.gjaer='torr'; S.oven='pizza'; S.mode='end';
        S.winStart='2026-08-09T10:30';
        const wd=document.getElementById('mob-wd'), wt=document.getElementById('mob-wt');
        if(wd) wd.value='2026-08-09'; if(wt) wt.value='10:30';
        const ed=document.getElementById('mob-ed'), et=document.getElementById('mob-et');
        const host=document.getElementById('mob-winres');
        const kortFor=navn=>{
          // kortene er søsken-diver; finn den som nevner metoden i tittelen
          const d=document.createElement('div'); d.innerHTML=host.innerHTML;
          return [...d.children].map(x=>x.outerHTML)
            .find(h=>new RegExp('font-weight:800[^>]*>'+navn).test(h))||'';
        };

        // (A) brukerens vindu: hurtig-kortet leder med den menneskelige
        ed.value='2026-08-10'; et.value='18:00';
        renderWindowPicker();
        const hk=kortFor(mN('hurtig'));
        // v0.780: plasseringen skal ligge innenfor PIZZATID (begge endene) —
        // ikke et hardkodet klokkeslett. Argumentene til applyWindowCandidateEarly
        // (span, startMs) er fasiten; teksten kan ikke sjekkes mot et tall som
        // med rette flytter seg når Pizzatid-planen endres.
        const mEarly=hk.match(/applyWindowCandidateEarly\([^)]*?,(\d+),(\d+)\)/);
        const iPizzatid=d=>inPizzatidWindow(d.getHours(),d.getMinutes(),d.getDay());
        const lederMenneskelig = !!mEarly
                              && /Begynn/.test(hk) && /stek/.test(hk)
                              && hk.indexOf('applyWindowCandidateEarly')<hk.indexOf('applyWindowCandidate(')
                              && iPizzatid(new Date(+mEarly[2]))
                              && iPizzatid(new Date(+mEarly[2]+(+mEarly[1])*60000));
        const nattErSekundær = /midt på natten/.test(hk)
                              && (hk.match(/midt på natten/g)||[]).length===1;

        // (B) brukerens andre vindu (55t): slakket prises med varselets ord
        ed.value='2026-08-11'; et.value='18:00';
        renderWindowPicker();
        const hk2=kortFor(mN('hurtig'));
        const fits=windowCandidates(new Date(2026,7,11,18,0),
                     Math.round((new Date(2026,7,11,18,0)-new Date(2026,7,9,10,30))/60000))
                     .filter(x=>x.best);
        const vinnerNavn=fits.length?mN(fits[0].method):'';
        const spillePrist = /går til spille/.test(hk2)
                         && vinnerNavn && hk2.includes(vinnerNavn);

        // (C) varselet tier i Fra–til, taler i Steketid — samme oppsett ellers
        S.method='hurtig'; S.hurtigH=16; _q10Memo={k:null,v:null};
        const iVindu=methodTimeWarningHTML();
        const win0=S.winStart; S.winStart=null;
        const iSteketid=methodTimeWarningHTML();
        S.winStart=win0;
        const varselTier = iVindu==='' && /går til spille|dårlig/.test(iSteketid||'');

        return {lederMenneskelig, nattErSekundær, spillePrist, varselTier,
                vinnerNavn, harHurtigkort:!!hk && !!hk2};
      } finally {
        window.Date=D0; Object.assign(S,saved); S.winStart=null;
        _betaMethods=null;
        if(savedFilter===null){ try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){} }
        else { try{ localStorage.setItem('pizzaBetaMethods',savedFilter); }catch(e){} }
        _q10Memo={k:null,v:null};
      }
    }""")
    ok146 = (r146.get('harHurtigkort') is True
             and r146.get('lederMenneskelig') is True
             and r146.get('nattErSekundær') is True
             and r146.get('spillePrist') is True
             and r146.get('varselTier') is True)
    results.append(('window_night_cards_lead_with_humane_and_app_speaks_with_one_voice',
                    ok146, r146))

    # v0.779 (skisse B, brukerens design): Fra–til stiller to spørsmål og
    # svarene bruker samme ord.
    #  1) Feltene har spørsmåls-overskrifter: «Når vil du begynne å lage
    #     deigen?» / «Når vil du steke?»
    #  2) Vinnerkortet bærer «✓ Beste alternativ»
    #  3) Hvert påfølgende kort som passer innledes med «eller dette valget»
    #  4) Hvert kort som passer leder med «Begynn … → stek …» — og tidene der
    #     er IKKE pynt: de må stemme med kandidatens faktiske plassering fra
    #     windowCandidates, ellers er linja bare en ny løgn med bedre overskrift.
    r147 = page.evaluate("""() => {
      const saved={...S}, D0=window.Date;
      const savedFilter=localStorage.getItem('pizzaBetaMethods');
      try{
        const FAST=new D0(2026,7,9,10,15).getTime(); const t0=D0.now();
        window.Date=class extends D0{
          constructor(...a){ if(!a.length) super(FAST+(D0.now()-t0)); else super(...a); }
          static now(){ return FAST+(D0.now()-t0); }
        };
        window._lang='no'; window._planChosen=true; setLayout('mob');
        _betaMethods=null; try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){}
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
        S.gjaer='torr'; S.oven='pizza'; S.mode='end';
        S.winStart='2026-08-09T10:30';
        const wd=document.getElementById('mob-wd'), wt=document.getElementById('mob-wt');
        if(wd) wd.value='2026-08-09'; if(wt) wt.value='10:30';
        const ed=document.getElementById('mob-ed'), et=document.getElementById('mob-et');
        ed.value='2026-08-11'; et.value='18:00';
        try{ mobSetMode('window'); }catch(e){}
        renderWindowPicker();
        const host=document.getElementById('mob-winres');
        const h=host.innerHTML, t=host.innerText;

        // 1) overskriftene — lest fra DOM-en, ikke fra kildekoden
        const lbl1=(document.getElementById('mob-bw-lbl')||{}).textContent||'';
        const lbl2=(document.getElementById('mob-be-lbl')||{}).textContent||'';
        const overskrifter = /Når vil du begynne å lage deigen\\?/.test(lbl1)
                          && /Når vil du steke\\?/.test(lbl2);
        // 2) + 3)
        const besteFørst = t.indexOf('Beste alternativ')>=0
                        && t.indexOf('Beste alternativ')<t.indexOf('eller dette valget');
        const bakeAt=new Date(2026,7,11,18,0);
        const win=Math.round((bakeAt-new Date(2026,7,9,10,30))/60000);
        const fits=windowCandidates(bakeAt,win).filter(x=>x.best);
        const antallSkiller=(t.match(/eller dette valget/g)||[]).length;
        const skillerPerKort = fits.length>1 && antallSkiller===fits.length-1;
        // 4) Begynn-linja per kort, sjekket mot motorens egne tall
        const d=document.createElement('div'); d.innerHTML=h;
        const kort=[...d.children].filter(x=>/Begynn/.test(x.textContent||''));
        const HH=x=>String(x.getHours()).padStart(2,'0')+':'+String(x.getMinutes()).padStart(2,'0');
        let linjerStemmer = kort.length===fits.length && kort.length>0;
        const detalj=[];
        fits.forEach(c=>{
          const st=new Date(bakeAt.getTime()-c.best.span*60000);
          // menneskelig plassering kan flytte tidene — da må klokkeslettet i
          // linja være ETT av de to gyldige parene (bakover eller flyttet)
          const kortH=kort.map(x=>x.textContent).find(x=>new RegExp(mN(c.method)).test(x))||'';
          const harBakover = kortH.includes(HH(st)) && kortH.includes('18:00');
          const harFlyttet = /ca\\./.test(kortH);
          detalj.push(`${c.method}: ${harBakover?'bakover':(harFlyttet?'flyttet':'MANGLER')}`);
          if(!harBakover && !harFlyttet) linjerStemmer=false;
        });
        const stekOrd = /→\\s*stek/.test(t) && !/→\\s*spis/.test(t);
        return {overskrifter, lbl1, lbl2, besteFørst, antallSkiller,
                nFits:fits.length, skillerPerKort, linjerStemmer, stekOrd, detalj};
      } finally {
        window.Date=D0; Object.assign(S,saved); S.winStart=null;
        _betaMethods=null;
        if(savedFilter===null){ try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){} }
        else { try{ localStorage.setItem('pizzaBetaMethods',savedFilter); }catch(e){} }
        try{ mobSetMode(uiMode()); }catch(e){}
        _q10Memo={k:null,v:null};
      }
    }""")
    ok147 = (r147.get('overskrifter') is True
             and r147.get('besteFørst') is True
             and r147.get('skillerPerKort') is True
             and r147.get('linjerStemmer') is True
             and r147.get('stekOrd') is True)
    results.append(('window_asks_two_questions_and_cards_answer_in_the_same_words',
                    ok147, r147))

    # v0.780: «Hva med å ikke foreslå oppstart på natta? Spesielt hvis det
    # finnes alternativ innenfor Pizzatid.» Fire deler:
    #  1) plasseringssøket foretrekker Pizzatid (begge endene), ikke bare
    #     «ikke natt» — testes med en KONSTRUERT plan (11–14 + 19–22) der de to
    #     regelsettene gir målbart ulike svar: ikke-natt-plasseringen (22:55 →
    #     15:15) har klar-tid UTENFOR planen, pizzatid-plasseringen må ha begge
    #     innenfor
    #  2) «start tidligere»-forslag skyves inn i Pizzatid når de er mulige
    #  3) ærlig-linja er relativ («i gang for … siden») — ingen natteklokkeslett
    #  4) knappe-underteksten er «da rekker den»
    r148 = page.evaluate("""() => {
      const saved={...S}, D0=window.Date, sched0=window._pizzatidSchedule;
      const savedFilter=localStorage.getItem('pizzaBetaMethods');
      try{
        const FAST=new D0(2026,7,9,10,15).getTime(); const t0=D0.now();
        window.Date=class extends D0{
          constructor(...a){ if(!a.length) super(FAST+(D0.now()-t0)); else super(...a); }
          static now(){ return FAST+(D0.now()-t0); }
        };
        window._lang='no'; window._planChosen=true; setLayout('mob');
        try{ localStorage.setItem('pizzaBetaMethods', JSON.stringify(
          {standard:false,poolish:true,biga:true,mania:false,hurtig:true,kveld:false})); }catch(e){}
        _betaMethods=null;
        const per=()=>[['11:00','14:00'],['19:00','22:00']];
        window._pizzatidSchedule={mon:per(),tue:per(),wed:per(),thu:per(),fri:per(),sat:per(),sun:per()};
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
        S.gjaer='torr'; S.oven='pizza'; S.mode='end';
        S.winStart='2026-08-09T10:30';
        const wd=document.getElementById('mob-wd'), wt=document.getElementById('mob-wt');
        if(wd) wd.value='2026-08-09'; if(wt) wt.value='10:30';
        const ed=document.getElementById('mob-ed'), et=document.getElementById('mob-et');
        ed.value='2026-08-10'; et.value='18:00';
        renderWindowPicker();
        const host=document.getElementById('mob-winres');
        const h=host.innerHTML, t=host.innerText;
        const inne=d=>inPizzatidWindow(d.getHours(),d.getMinutes(),d.getDay());

        // 1) hurtig-kortet (natt bakover) leder med en plassering i Pizzatid
        const dEl=document.createElement('div'); dEl.innerHTML=h;
        const hk=[...dEl.children].map(x=>x.outerHTML)
          .find(x=>new RegExp('font-weight:800[^>]*>'+mN('hurtig')).test(x))||'';
        const mE=hk.match(/applyWindowCandidateEarly\\([^)]*?,(\\d+),(\\d+)\\)/);
        let beggeIPizzatid=false, ikkeNattFasit=false;
        if(mE){
          const s=new Date(+mE[2]), r=new Date(+mE[2]+(+mE[1])*60000);
          beggeIPizzatid = inne(s) && inne(r);
          // og dette er IKKE bare ikke-natt-svaret: 15:15-klar ligger utenfor
          // planen, så pizzatid-passet må ha valgt noe annet
          ikkeNattFasit = r.getHours()===15;
        }

        // 2) «start tidligere» innenfor Pizzatid der den er mulig: senere vindu
        ed.value='2026-08-12'; et.value='18:00';
        S.winStart='2026-08-11T18:00';
        if(wd) wd.value='2026-08-11'; if(wt) wt.value='18:00';
        renderWindowPicker();
        const h2=host.innerHTML;
        const startAt2=new Date(2026,7,11,18,0);
        const mS=[...h2.matchAll(/applyWindowShiftStart\\([^)]*,(\\d+)\\)/g)].map(x=>+x[1]);
        const nå=new Date();
        const startForslagOk = mS.length>0 && mS.every(sh=>{
          const d2=new Date(startAt2.getTime()-sh*60000);
          return d2.getTime()>=nå.getTime() && inne(d2);
        });

        // 3) + 4) tilbake til det umulige scenariet
        ed.value='2026-08-10'; et.value='18:00';
        S.winStart='2026-08-09T10:30';
        if(wd) wd.value='2026-08-09'; if(wt) wt.value='10:30';
        renderWindowPicker();
        const t3=host.innerText;
        const relativLinje=/i gang for .+ siden/.test(t3);
        const ingenNatteklokke=!/trengte oppstart/.test(t3);
        const daRekker=/da rekker den/.test(t3) && !/samme klokkeslett/.test(t3);

        return {fantEarly:!!mE, beggeIPizzatid, ikkeNattFasit,
                nStartForslag:mS.length, startForslagOk,
                relativLinje, ingenNatteklokke, daRekker};
      } finally {
        window.Date=D0; Object.assign(S,saved); S.winStart=null;
        window._pizzatidSchedule=sched0; _betaMethods=null;
        if(savedFilter===null){ try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){} }
        else { try{ localStorage.setItem('pizzaBetaMethods',savedFilter); }catch(e){} }
        try{ mobSetMode(uiMode()); }catch(e){}
        _q10Memo={k:null,v:null};
      }
    }""")
    ok148 = (r148.get('fantEarly') is True
             and r148.get('beggeIPizzatid') is True
             and r148.get('ikkeNattFasit') is False
             and r148.get('startForslagOk') is True
             and r148.get('relativLinje') is True
             and r148.get('ingenNatteklokke') is True
             and r148.get('daRekker') is True)
    results.append(('window_prefers_pizzatid_and_speaks_relative_time', ok148, r148))

    # v0.781: «Reduser hevetiden. Hva gjør den her?» Målt svar: INGENTING.
    # Målet (Doppio Zeros tak, 24t) krever 18t kjøl; Langtidsdeigens minimum er
    # 24t; klampen ga verdien man alt sto på, og varselet ble stående. Tre krav:
    #  1) knappen vises IKKE når ingen justering kan lande i melets spenn
    #  2) når den VISES, leverer den: klikket lander innenfor, varselet
    #     forsvinner. Øk-siden rundet før NED og kunne lande under minimum —
    #     «Øk» som ikke økte nok; nå rundes det opp for kort tid
    #  3) Fra–til-kortene priser melet FØR du velger — windowCandidates sjekket
    #     bare det globale taket (120t), aldri melet ditt. Målt: alle tre
    #     kaldhevingskortene over Doppio Zeros tak, og varselet skjente rett
    #     etter «Bruk denne». Fjerde forekomst av to-dommere-mønsteret.
    r149 = page.evaluate("""() => {
      const saved={...S}, D0=window.Date;
      const savedFilter=localStorage.getItem('pizzaBetaMethods');
      try{
        const FAST=new D0(2026,7,9,10,15).getTime(); const t0=D0.now();
        window.Date=class extends D0{
          constructor(...a){ if(!a.length) super(FAST+(D0.now()-t0)); else super(...a); }
          static now(){ return FAST+(D0.now()-t0); }
        };
        window._lang='no'; window._planChosen=true; setLayout('mob');
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
        S.gjaer='torr'; S.oven='pizza'; S.mode='end'; S.winStart=null;
        const ed=document.getElementById('mob-ed'), et=document.getElementById('mob-et');
        ed.value='2026-08-11'; et.value='18:00';

        // 1) no-op-tilfellet: standard + Doppio Zero + cold 24 → 25t mot tak 24
        S.method='standard'; S.meltype='doppio_zero'; S.cold=24; _q10Memo={k:null,v:null};
        const h1=meltypeWarningHTML();
        const knappSkjult = !!h1 && !/Reduser hevetiden|Øk hevetiden/.test(h1);
        const melbytteStår = /Bytt til/.test(h1||'');
        const fixNull = meltypeFermentFix()===null;

        // 2a) Reduser-siden leverer: standard + cold 96 (~97t) mot Pizzeria
        //     (12–48) → 42t kjøl er mulig → innenfor → knapp vises og virker
        S.method='standard'; S.cold=96; S.meltype='pizzeria'; _q10Memo={k:null,v:null};
        const h2=meltypeWarningHTML();
        const redTilbys=/Reduser hevetiden/.test(h2||'');
        let redLeverer=null;
        if(redTilbys){
          meltypeWarnReduceFerment(); _q10Memo={k:null,v:null};
          const th=totalFermentHours();
          const fl=MELTYPER.find(m=>m.v==='pizzeria');
          redLeverer = th>=fl.ferm.mn && th<=fl.ferm.mx && !meltypeWarningHTML();
        }
        // 2b) Øk-siden + ceil-fiksen: syntetisk mel mn 48. floor ville gitt 42t
        //     kjøl → ~43t total < 48 → «Øk» som ikke økte nok. Ceil gir 48t →
        //     ~49t → innenfor. Seed-melene kan ikke treffe denne grenen (høyeste
        //     mn er 24 og standard-total er alltid ≥25), derfor syntetisk.
        MELTYPER.push({v:'__testmel',t:'Testmel',ferm:{mn:48,mx:120},hydroRange:{mn:50,mx:80}});
        S.method='standard'; S.cold=24; S.meltype='__testmel'; _q10Memo={k:null,v:null};
        const h3=meltypeWarningHTML();
        const økTilbys=/Øk hevetiden/.test(h3||'');
        let økLeverer=null, økTimer=null;
        if(økTilbys){
          meltypeWarnReduceFerment(); _q10Memo={k:null,v:null};
          økTimer=totalFermentHours();
          økLeverer = økTimer>=48 && økTimer<=120 && !meltypeWarningHTML();
        }

        // 3) Fra–til-kortene priser melet
        S.method='standard'; S.meltype='doppio_zero'; S.cold=24; _q10Memo={k:null,v:null};
        S.winStart='2026-08-09T10:30';
        const wd=document.getElementById('mob-wd'), wt=document.getElementById('mob-wt');
        if(wd) wd.value='2026-08-09'; if(wt) wt.value='10:30';
        _betaMethods=null; try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){}
        renderWindowPicker();
        const t3=document.getElementById('mob-winres').innerText;
        const melPrist = /over det Caputo Doppio Zero er ment for/.test(t3);
        // og med et mel som tåler alt skal prisen IKKE stå der
        S.meltype='manitoba'; _q10Memo={k:null,v:null};
        renderWindowPicker();
        const t4=document.getElementById('mob-winres').innerText;
        const ingenPrisNårOk = !/ er ment for/.test(t4) || /kortere enn/.test(t4);

        return {knappSkjult, melbytteStår, fixNull,
                redTilbys, redLeverer, økTilbys, økLeverer,
                økTimer:økTimer==null?null:Math.round(økTimer*10)/10,
                melPrist, ingenPrisNårOk};
      } finally {
        window.Date=D0; Object.assign(S,saved); S.winStart=null;
        _betaMethods=null;
        const ti=MELTYPER.findIndex(m=>m.v==='__testmel');
        if(ti>=0) MELTYPER.splice(ti,1);
        if(savedFilter===null){ try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){} }
        else { try{ localStorage.setItem('pizzaBetaMethods',savedFilter); }catch(e){} }
        try{ mobSetMode(uiMode()); }catch(e){}
        _q10Memo={k:null,v:null};
      }
    }""")
    ok149 = (r149.get('knappSkjult') is True
             and r149.get('melbytteStår') is True
             and r149.get('fixNull') is True
             and r149.get('redTilbys') is True
             and r149.get('redLeverer') is True
             and r149.get('økTilbys') is True
             and r149.get('økLeverer') is True
             and r149.get('melPrist') is True
             and r149.get('ingenPrisNårOk') is True)
    results.append(('flour_fix_button_only_shown_when_it_delivers_and_cards_price_the_flour',
                    ok149, r149))

    # v0.782: «Ingen som treffer. Men om jeg flytter steketid til 1900 samme dag
    # så treffer den.» Målt (søn 21:44, stek man 18:00): ingen konfliktfri
    # kandidat — men 18:30 ga null konflikter. Appen visste svaret og sa det
    # ikke. Nå: «Stek heller …»-forslag når ingenting treffer, OG Smart-plan-
    # kortene bruker Fra–til-språket (Beste alternativ / eller dette valget).
    #
    # Tre feller testen må ta:
    #  - forslaget skal VERIFISERE null konflikter, ikke blindt foreslå +30
    #    (testes med en bitteliten Pizzatid der ingenting innen ±3t treffer —
    #    da skal forslaget UTEBLI)
    #  - forslaget skal ikke vises når søket alt treffer
    #  - klikket skal føre til et resultat som faktisk treffer
    r150 = page.evaluate("""() => {
      const saved={...S}, D0=window.Date, sched0=window._pizzatidSchedule;
      const savedFilter=localStorage.getItem('pizzaBetaMethods');
      const boks=document.createElement('div');
      try{
        const FAST=new D0(2026,7,9,21,44).getTime(); const t0=D0.now();
        window.Date=class extends D0{
          constructor(...a){ if(!a.length) super(FAST+(D0.now()-t0)); else super(...a); }
          static now(){ return FAST+(D0.now()-t0); }
        };
        window._lang='no'; window._planChosen=true; setLayout('mob');
        _betaMethods=null; try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){}
        window._pizzatidSchedule=defaultPizzatidSchedule();
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
        S.gjaer='torr'; S.oven='pizza'; _q10Memo={k:null,v:null};
        boks.id='t-stekheller'; boks.style.cssText='position:fixed;left:-9999px;width:360px';
        document.body.appendChild(boks);
        const vis=(h,mm)=>{ const a=new Date(2026,7,10,h,mm||0);
          renderResultBlock('t-stekheller', fDT(a), a.toISOString());
          return {html:boks.innerHTML, txt:boks.innerText}; };

        // 1) 18:00: ingenting treffer → forslag med VERIFISERT tidspunkt
        const v18=vis(18,0);
        const mIso=v18.html.match(/betaStekHeller\\('([^']+)'\\)/);
        let forslagTreffer=null, foreslått=null;
        if(mIso){
          foreslått=new Date(mIso[1]);
          const res2=searchAllMethods(foreslått);
          forslagTreffer=res2.some(c=>c.violations===0 && c.feasible!==false)
                      && foreslått.getTime()>Date.now()
                      && !isNightHour(foreslått.getHours());
        }
        // og klikket leverer: sett feltene som betaStekHeller gjør, søk på nytt
        let klikkTreffer=null;
        if(mIso){
          const res3=searchAllMethods(new Date(mIso[1]));
          klikkTreffer=res3.length>0 && res3[0].violations===0;
        }

        // 2) 20:00: treffer allerede → ikke noe forslag
        const v20=vis(20,0);
        const ingenNårOk=!/Stek heller/.test(v20.txt);

        // 3) bitteliten Pizzatid: ingenting innen ±3t treffer → forslaget UTEBLIR.
        //    En blind «+30»-variant ville foreslått noe her og blitt avslørt.
        const per=()=>[['12:00','12:30']];
        window._pizzatidSchedule={mon:per(),tue:per(),wed:per(),thu:per(),fri:per(),sat:per(),sun:per()};
        const vTrang=vis(18,0);
        const ingenNårUmulig=!/Stek heller/.test(vTrang.txt);
        window._pizzatidSchedule=defaultPizzatidSchedule();

        // 4) likhet med Fra–til: Beste alternativ + skiller mellom kortene
        const v18b=vis(18,0);
        const antallKort=(v18b.html.match(/class="beta-card/g)||[]).length;
        const antallSkiller=(v18b.txt.match(/eller dette valget/gi)||[]).length;
        // innerText er uppercase via CSS text-transform — søk uavhengig av det
        const lo=v18b.txt.toLowerCase();
        const likhet=lo.includes('beste alternativ')
                  && antallKort>1 && antallSkiller===antallKort-1
                  && lo.indexOf('beste alternativ')<lo.indexOf('eller dette valget');

        return {fantForslag:!!mIso, foreslått:foreslått?fDT(foreslått):null,
                forslagTreffer, klikkTreffer, ingenNårOk, ingenNårUmulig,
                antallKort, antallSkiller, likhet};
      } finally {
        boks.remove(); window.Date=D0; Object.assign(S,saved);
        window._pizzatidSchedule=sched0; _betaMethods=null;
        if(savedFilter===null){ try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){} }
        else { try{ localStorage.setItem('pizzaBetaMethods',savedFilter); }catch(e){} }
        _q10Memo={k:null,v:null};
      }
    }""")
    ok150 = (r150.get('fantForslag') is True
             and r150.get('forslagTreffer') is True
             and r150.get('klikkTreffer') is True
             and r150.get('ingenNårOk') is True
             and r150.get('ingenNårUmulig') is True
             and r150.get('likhet') is True)
    results.append(('smartplan_offers_a_verified_bake_shift_and_ranks_like_fra_til',
                    ok150, r150))

    # v0.783: «virker, men er litt vanskelig å treffe». Målt: kravet var
    # FARTSAVHENGIG — 400 ms-flick trengte 41 % reise, 700 ms-vink 59 %,
    # 1000 ms-vink 81 %, og over ~1,2 s var det UMULIG uansett størrelse.
    # To årsaker, begge fikset:
    #  - sporet ble klippet av et 700 ms rullerende vindu → klippes nå av
    #    RETNINGSSKIFTE, med 2,5 s tak (drift-vern)
    #  - rolig bevegelse flytter hånda <1 px/frame i 32×24, og fersk
    #    frame-differanse falt under støygulvet → «rolig» referanse ~240 ms
    #    bak, LÅST per spor (fritt valg per frame ga sentroide-hopp som
    #    flip-resetten leste som retningsskifte)
    # Tre porter: rask flick virker fortsatt, rolig stort vink virker NÅ, og
    # 5 sekunders drift (forbipasserende) utløser fortsatt ingenting.
    r151 = page.evaluate("""async () => {
      try{ localStorage.setItem('pizzaSensorInfo','1'); }catch(e){}
      window._lang='no'; window._planChosen=true; setLayout('mob');
      if(!(window._steps||[]).length) window._steps=stepsForAnchor(new Date(2027,2,3,10,0));
      const c=document.createElement('canvas'); c.width=320; c.height=240;
      const g=c.getContext('2d'); let hx=null, hy=120;
      const tegn=()=>{ g.fillStyle='#eee'; g.fillRect(0,0,320,240);
        if(hx!==null){ g.fillStyle='#111'; g.fillRect(hx-45,hy-40,90,80); } };
      tegn();
      openFocus(); focusGoto(0);
      const org=window.vinkUtløst; let truffet=null;
      window.vinkUtløst=r=>{ truffet=r; };
      try{
        vinkStart(c.captureStream(30));
        await new Promise(r=>setTimeout(r,400));
        const vink=async(x0,x1,varighet)=>{
          const steg=Math.max(6,Math.round(varighet/45));
          VINK.spor=[]; VINK.sistUtløst=0; truffet=null;
          for(let i=0;i<=steg;i++){
            hx=x0+(x1-x0)*i/steg; tegn();
            await new Promise(r=>setTimeout(r,varighet/steg));
          }
          hx=null; tegn();
          await new Promise(r=>setTimeout(r,350));
          return truffet!==null;
        };
        const raskFlick   = await vink(60,260,400);    // 63 % på 400 ms
        // 2,0 s: utenfor gammelt vindu SELV med ny terskel (0,63×0,7/2,0=0,22
        // < 0,28) — 1,4 s var det ikke lenger etter terskeljusteringen, og
        // vindus-mutasjonen slapp gjennom.
        const roligVink   = await vink(60,260,2000);   // 63 % på 2 s — FØR: umulig
        const drift       = await vink(60,260,5000);   // 63 % på 5 s — forbipasserende
        return {raskFlick, roligVink, driftUtløste:drift};
      } finally {
        window.vinkUtløst=org; vinkStopp(); closeFocus();
      }
    }""")
    ok151 = (r151.get('raskFlick') is True
             and r151.get('roligVink') is True
             and r151.get('driftUtløste') is False)
    results.append(('wave_accepts_calm_waves_but_not_passersby_drift', ok151, r151))

    # v0.774: «Fikk bare biga som alternativ.» Målt for et anker 7 døgn frem:
    # topp 3 var Biga 48t / 46t / 44t — vinnerens egne naboer fra søkegitteret —
    # mens Poolish 43t og Langtidsdeig 25t lå på plass 4 og 6. Samme metode
    # minus to timer er ikke et alternativ. Kortene tar nå beste kandidat per
    # ANNEN metode (betaKortUtvalg).
    #
    # Tre ting som hver kan ryke stille:
    #  1) SPREDNING: med ≥3 metoder i pulja skal kortene ha 3 ulike metoder.
    #  2) INDEKS: knappene peker inn i RESULTS, og med spredning er kortposisjon
    #     og resultatplass ulike tall. Testes ved faktisk KLIKK på kort 2 —
    #     naiv implementasjon åpner Biga 46t (results[1]) i stedet for Poolish.
    #  3) ÆRLIG DEIGBLOKK: «gjæren er eneste forskjell» var målt sann for
    #     nabokort. Mania har egen publisert oppskrift (320g vann, 15g salt) —
    #     står den på et kort, må teksten si det i stedet.
    r144 = page.evaluate("""() => {
      const saved={...S}, savedFilter=localStorage.getItem('pizzaBetaMethods');
      const boks=document.createElement('div');
      try{
        window._lang='no'; window._planChosen=true; setLayout('mob');
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
        S.oven='pizza'; S.gjaer='torr'; _q10Memo={k:null,v:null};
        _betaMethods=null; try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){}
        boks.id='test-beta-kort'; boks.style.cssText='position:fixed;left:-9999px;width:360px';
        document.body.appendChild(boks);
        const anchor=new Date(2027,2,13,18,0); // 7 døgn frem fra testklokka? Nei — fast, langt anker.
        renderResultBlock('test-beta-kort', fDT(anchor), anchor.toISOString());
        const res=searchAllMethods(anchor);
        const kort=betaKortUtvalg(res);
        const metoder=kort.map(c=>c.snapshot.method);
        const iPulja=new Set(res.map(c=>c.snapshot.method)).size;
        const spredning = iPulja>=3 ? new Set(metoder).size===3 : null;
        // 2) klikk på ANDRE kortets knapp og se hvilken metode som faktisk åpnes
        const knapper=[...boks.querySelectorAll('.beta-use')];
        knapper[1].click();
        const åpnetRiktig = S.method===metoder[1] && metoder[1]!==metoder[0];
        // 3) deigblokk-ærlighet: tving Mania inn på et kort
        Object.assign(S,saved); _q10Memo={k:null,v:null};
        try{ localStorage.setItem('pizzaBetaMethods',
          JSON.stringify({standard:false,poolish:false,biga:true,mania:true,hurtig:false,kveld:false})); }catch(e){}
        _betaMethods=null;
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.gjaer='torr';
        renderResultBlock('test-beta-kort', fDT(anchor), anchor.toISOString());
        const t2=boks.innerText;
        const maniaPåKort=[...boks.querySelectorAll('.beta-card')].some(e=>/Mania/.test(e.textContent));
        const ærligNote = !maniaPåKort
          || (/følger sin egen oppskrift/.test(t2) && !/eneste som skiller/.test(t2));
        return {metoder, iPulja, spredning, åpnetRiktig, maniaPåKort, ærligNote};
      } finally {
        boks.remove(); Object.assign(S,saved); _q10Memo={k:null,v:null};
        _betaMethods=null;
        if(savedFilter===null){ try{ localStorage.removeItem('pizzaBetaMethods'); }catch(e){} }
        else { try{ localStorage.setItem('pizzaBetaMethods',savedFilter); }catch(e){} }
      }
    }""")
    ok144 = (r144.get('spredning') is True and r144.get('åpnetRiktig') is True
             and r144.get('maniaPåKort') is True and r144.get('ærligNote') is True)
    results.append(('smartplan_alternatives_are_other_methods_and_buttons_open_them', ok144, r144))


# v0.837: RENT KUTT — ingen test flyttet eller omdøpt, kun et nytt kuttpunkt
# (samme disiplin som gruppene selv, v0.789). resten av gruppe 7 — kuttet skiller wave_accepts-delen (~11 s) fra den lette halen.
# Segmentet starter fra DEF som alle andre (reset i run_behavioral_tests),
# og kan dermed shardes alene i parallellkjøringen.
def _atferd_7b(page, results):

    # v0.741 (F24): gjærtesten. F24 kunne ikke avgjøres ved tastaturet — den
    # krever bakst — så appen har fått en utfordrer man kan slå på og bake mot.
    # Fem ting må holde, og den første er den viktigste:
    #  1) AV SOM STANDARD. En eksisterende bruker skal ikke merke at funksjonen
    #     finnes før hen slår den på. Ryker denne, har vi endret gjærmengden til
    #     alle uten å spørre — nøyaktig det F24 sa vi ikke kunne gjøre.
    #  2) Den treffer de tre metodene som fortsatt bruker tabellene, og BARE dem.
    #     Lista leses fra METHODS (F21), ikke fra en hardkodet kopi her.
    #  3) Begge tallene vises. En test som bare viser det nye tallet er ikke en
    #     test, det er en endring — da kan man ikke vurdere resultatet etterpå.
    #  4) Stegene og oppskriften viser SAMME gjær (F17-kontrakten må overleve).
    #  5) Valget lagres med deigen, ellers vet man ikke hvilken gjærmengde
    #     terningkastet i Deiger-fanen faktisk gjelder — og da er forsøket verdiløst.
    r119 = page.evaluate("""() => {
      const saved={...S};
      const sett=m=>{ S.method=m; S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22;
        S.fridgeC=3; S.cold=24; S.poolishH=14; S.poolishCold=false; S.poolishPauseH=0;
        S.bigaH=18; S.kveldH=10; S.hurtigH=4; S.gjaer='torr'; S.oven='vanlig'; S.mode='start';
        _q10Memo={k:null,v:null}; };

      const standardAv = DEF.gjaertest===false;
      const lagresMedDeig = SETUP_FIELDS.includes('gjaertest');

      // Registeret bestemmer hvem som kan utfordres — ingen liste duplisert her.
      // v0.828 (tilsiktet endring): Kveldsdeig UT av registeret. Q10-utfordreren
      // ga +103–133% der, men var ren ekstrapolering (K kalibrert paa belastning
      // 9,9–19,7 ekvivalenttimer, kveld ligger paa 3,9–6,1), og baade v0.475-
      // empirien og eksterne normtall stoetter tabellen. Gjenaapnes kun ved aa
      // BAKE duellen — da flyttes metoden tilbake hit.
      const kanUtfordres = Object.keys(METHODS).filter(methodAllowsYeastTest).sort();
      const forventet = ['biga','poolish'];
      const registerStemmer = JSON.stringify(kanUtfordres)===JSON.stringify(forventet);

      const ut={};
      for(const m of ['standard','poolish','biga','kveld','mania','hurtig']){
        sett(m); S.gjaertest=false; const av=recipeFor().yDry;
        sett(m); S.gjaertest=true;  const paa=recipeFor().yDry;
        const rad=baseIngredientRows({mel:500,vann:325,hydro:65,salt:14,oil:0,butter:0,
                                      sugar:0,gjaer:paa+'g'}).filter(r=>r.k==='Gjærtest');
        ut[m]={av,paa,endret:av!==paa,harRad:rad.length===1,
               radTekst:rad.length?rad[0].v:null};
      }
      // De to skal endre seg OG ha sammenligningsrad; de fire andre ingen av
      // delene — kveld staar naa i nei-gruppen (v0.828).
      const endrerRiktige = forventet.every(m=>ut[m].endret && ut[m].harRad)
                         && ['standard','mania','hurtig','kveld'].every(m=>!ut[m].endret && !ut[m].harRad);
      // Raden må oppgi det gamle tallet, ikke bare en prosent uten referanse.
      const radViserBegge = forventet.every(m=>ut[m].radTekst && ut[m].radTekst.includes(String(ut[m].av)));
      // Retningen: poolish/biga ned. (Kveld pekte opp — det var nettopp
      // ekstrapoleringen som fikk den ut av registeret i v0.828.)
      const retning = ut.poolish.paa<ut.poolish.av && ut.biga.paa<ut.biga.av;

      // F17: stegene må vise samme gjær som oppskriften, også med testen på.
      let stegStemmer=true;
      for(const m of forventet){
        sett(m); S.gjaertest=true;
        const rec=recipeFor();
        const st=stepsForAnchor(new Date(2027,2,3,10,0));
        const alle=st.map(s=>(s.needs||[]).join(' ')+' '+(s.desc||'')).join(' ');
        if(!alle.includes(String(rec.yDry))) stegStemmer=false;
      }

      // Kopien må si fra at testen er på — ellers måler både et menneske og
      // DEL 2 i sjekk-instruksjonen 0,48g mot vanlige poolish-mengder og melder
      // et bevisst valg som feil.
      // v0.754: men den skal oppgi ÉN mengde. Før sto «Gjærtest (beta): PÅ —
      // Poolish gir normalt 1.13g (−58%)» på egen linje: to tall for én
      // ingrediens, og leseren måtte selv finne ut hvilket som gjaldt.
      // Sammenligningen hører hjemme i appen, der forsøket kjøres, ikke i en
      // oppskrift man sender videre.
      sett('poolish'); S.gjaertest=true;
      let fanget='';
      try{ if(!navigator.clipboard) Object.defineProperty(navigator,'clipboard',{value:{},configurable:true});
           navigator.clipboard.writeText=t=>{fanget=t;return Promise.resolve();}; }catch(e){}
      try{ copyP(stepsForAnchor(new Date(2027,2,3,10,0))); }catch(e){ fanget='ERR:'+e; }
      const kopiSierFra = /forsøksmengde — gjærtest på/.test(fanget);
      // v0.761: og HVOR MYE. Uten størrelsen leste en ekstern gjennomgang
      // forsøkstallet som oppskriftens normale mengde og begrunnet det bort.
      // Ett tall og én retning — ikke to mengder å velge mellom.
      const kopiSierHvorMye = /gjærtest på, [+−-]?\d+% mot vanlig/.test(fanget);
      // Og den gamle sammenligningen skal være borte: ingen «normalt», ingen
      // prosent, ingen alternativ gjærmengde noe sted i kopien.
      const kopiHarBareEttTall = !/Gjærtest \\(beta\\)/.test(fanget)
                              && !/1\\.13g/.test(fanget)
                              && /0\\.48g/.test(fanget);
      // Og den må TIE når testen er av.
      sett('poolish'); S.gjaertest=false; fanget='';
      try{ copyP(stepsForAnchor(new Date(2027,2,3,10,0))); }catch(e){}
      const kopiTierNårAv = !/gjærtest|forsøksmengde/i.test(fanget);

      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {standardAv,lagresMedDeig,registerStemmer,endrerRiktige,radViserBegge,
              retning,stegStemmer,kopiSierFra,kopiSierHvorMye,kopiHarBareEttTall,kopiTierNårAv,
              kanUtfordres,detaljer:ut};
    }""")
    ok119 = all(r119.get(k) for k in [
        'standardAv', 'lagresMedDeig', 'registerStemmer', 'endrerRiktige', 'radViserBegge',
        'retning', 'stegStemmer', 'kopiSierFra', 'kopiSierHvorMye', 'kopiHarBareEttTall',
        'kopiTierNårAv'])
    results.append(('yeast_test_challenges_two_methods_off_by_default', ok119, r119))

    # v0.742: fem funn fra en gjennomgang av en generert plan (200g mel,
    # napoletansk, Langtidsdeig, pizzaovn). Alle fem er motsigelser mellom to
    # steder i samme plan — nøyaktig klassen lag 3 er bygget for å finne.
    #  1) flourForCount(1) svarte 200g mel, som gir et emne på 336g — 24% over de
    #     270g funksjonen selv regner ut fra. Gulvet på 200 overstyrte målvekten.
    #  2) Rundingen av antall emner ga sagtann fra −19% til +49% uten at planen
    #     sa fra. Den kan ikke fjernes (antallet MÅ være helt), men den kan opplyses.
    #  3) Romhevingen ba deg windowpane-teste midt i hevingen, mens steget over sa
    #     windowpane er sluttpunktet for eltingen — og de tre andre metodene brukte
    #     fingertrykk-testen på samme fase.
    #  4) Forvarmingssteget og stekesteget hadde ORDRETT samme tips, og for
    #     napoletansk ba stekesteget deg forvarme 20 minutter etter at du gjorde det.
    #  5) Forvarmingens «hvorfor» snakket om pizzastein også når beskrivelsen
    #     bevisst lot være (pizzaovn har dekke, ikke løs stein).
    r120 = page.evaluate("""() => {
      const saved={...S};
      const sett=(mel,ovn)=>{ S.type='napoletana'; S.method='standard'; S.mel=mel;
        S.hydro=65; S.cold=24; S.temp=22; S.fridgeC=3; S.oven=ovn; S.gjaer='torr';
        S.mode='start'; S.kjokkenmaskin='manuell'; S.gjaertest=false;
        _q10Memo={k:null,v:null}; };

      // 1) Appens egen anbefaling må treffe sin egen målvekt, for hver type.
      let anbefalingTreffer=true;
      for(const t of ['napoletana','newyork','langpanne','chicago']){
        S.type=t; S.hydro=65;
        for(const n of [1,2,3]){
          const før=S.mel; S.mel=flourForCount(n); _q10Memo={k:null,v:null};
          const p=pc(), mål=targetBallWeight();
          if(Math.abs(p.perPizza/mål-1)>0.12) anbefalingTreffer=false;
          S.mel=før;
        }
      }
      // Gulvet skal ikke lenger løfte n=1 over målvekten.
      S.type='napoletana'; S.hydro=65;
      const melFor1 = flourForCount(1);

      // 2) Varselet: sier fra ved 200g, tier ved 160g og 500g.
      sett(200,'pizza'); const v200=ballWeightNote();
      sett(160,'pizza'); const v160=ballWeightNote();
      sett(500,'pizza'); const v500=ballWeightNote();
      const varselStemmer = v200 && v200.pst===24 && v200.forslag===160
                         && v160===null && v500===null;
      // Forslaget må faktisk treffe når man følger det.
      sett(v200?v200.forslag:160,'pizza');
      const forslagTreffer = ballWeightNote()===null;

      // 3–5) Tekstene i den ekte stegkjeden.
      const les=(mel,ovn)=>{ sett(mel,ovn);
        const st=stepsForAnchor(new Date(2026,7,7,8,24));
        const f=t=>st.find(s=>s.title.includes(t))||{};
        return {heving:f('Romtemperaturheving').tip||'', forvarmTip:f('Sett på ovnen').tip||'',
                forvarmWhy:f('Sett på ovnen').why||'', stek:f('Strekk og stek').tip||''}; };
      const pizzaOvn=les(200,'pizza'), vanligOvn=les(200,'vanlig');

      // 3) Ingen windowpane i hevesteget, og samme tips som de andre metodene.
      const ingenWindowpaneIHeving = !/windowpane/i.test(pizzaOvn.heving);
      const sammeSomAndreMetoder = pizzaOvn.heving===TIP.roomRise;

      // 4) Nabostegene må ikke være ordrett like, og stekesteget skal ikke be deg
      //    forvarme — det er gjort for lengst når du står der.
      const ikkeIdentiske = pizzaOvn.forvarmTip!==pizzaOvn.stek
                         && vanligOvn.forvarmTip!==vanligOvn.stek;
      const stekTierOmForvarming = !/forvarm|preheat/i.test(pizzaOvn.stek)
                                && !/forvarm|preheat/i.test(vanligOvn.stek);

      // 5) Stein nevnes bare når det ER en stein (vanlig ovn + napoletansk/NY).
      const steinBareNårDenFinnes = !/stein/i.test(pizzaOvn.forvarmWhy)
                                 && /stein/i.test(vanligOvn.forvarmWhy);
      // Og pizzaovn-brukeren skal ikke få råd om en ovnstermostat den ikke har.
      const ingenTermostatIPizzaovn = !/termostat/i.test(pizzaOvn.forvarmTip);

      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {anbefalingTreffer, melFor1, gulvSenket:melFor1===160,
              varselStemmer, forslagTreffer, ingenWindowpaneIHeving, sammeSomAndreMetoder,
              ikkeIdentiske, stekTierOmForvarming, steinBareNårDenFinnes,
              ingenTermostatIPizzaovn, v200};
    }""")
    ok120 = all(r120.get(k) for k in [
        'anbefalingTreffer', 'gulvSenket', 'varselStemmer', 'forslagTreffer',
        'ingenWindowpaneIHeving', 'sammeSomAndreMetoder', 'ikkeIdentiske',
        'stekTierOmForvarming', 'steinBareNårDenFinnes', 'ingenTermostatIPizzaovn'])
    results.append(('plan_review_findings_ball_weight_and_duplicate_tips', ok120, r120))

    # v0.743: to funn til fra en ekstern gjennomgang av en Kveldsdeig-plan.
    #  1) Appen har alltid vært nøye med selve tellingen («Del i 1 emne à ca. 269g»)
    #     og så fortsatt i flertall i alt rundt: «La emnene stå urørt», «Ikke åpne
    #     boksene», «Ikke stable boksene tett i høyden» — det siste rent meningsløst
    #     med én boks. Det ble mer synlig med v0.742, som gjorde én pizza til det
    #     vanlige tilfellet (flourForCount(1) svarer nå 160g).
    #  2) Kveldsdeigens «hvorfor» sa «Kortere enn standardmetodens 4 timer». Det var
    #     riktig helt til F14 (v0.720) gjorde standardmetodens benketid
    #     temperaturavhengig: 6,4t ved 18°C, 2t ved 28°C. Tallet stemte da bare ved
    #     nøyaktig 22°C — samme klasse som forvarmingsfeilen i v0.737, der et tall i
    #     prosa ikke kom fra funksjonen tidsplanen faktisk bruker.
    r121 = page.evaluate("""() => {
      const saved={...S};
      // Flertallsord som BARE gir mening om det er flere emner. «de» og «dem» er
      // utelatt med vilje — «de 10g vannet du holdt av» er bestemt artikkel, ikke
      // flertall, og ville gitt falske treff.
      const FLERTALL=/\\b(emnene|boksene|deigemnene|the balls|the containers|the boxes)\\b/i;
      const funn=[];
      for(const m of ['standard','poolish','biga','mania','hurtig','kveld'])
      for(const lang of ['no','en']){
        window._lang=lang;
        S.method=m; S.type='napoletana'; S.mel=160; S.hydro=65; S.cold=24;
        S.temp=22; S.fridgeC=3; S.oven='pizza'; S.gjaer='torr'; S.mode='start';
        S.kveldH=10; S.hurtigH=4; S.poolishH=14; S.bigaH=18; S.gjaertest=false;
        _q10Memo={k:null,v:null};
        let st=null; try{ st=stepsForAnchor(new Date(2026,7,7,10,0)); }catch(e){ continue; }
        if(pc().count!==1) { funn.push(`${m}: forventet 1 emne, fikk ${pc().count}`); continue; }
        for(const s of st){
          for(const [felt,txt] of [['desc',s.desc||''],['tip',s.tip||''],['why',s.why||''],
                                   ['substeps',(s.substeps||[]).join(' | ')],
                                   ['needs',(s.needs||[]).join(' | ')]]){
            const t=FLERTALL.exec(txt);
            if(t) funn.push(`${m}/${lang} · ${s.title} · ${felt}: «${t[1]}»`);
          }
        }
      }
      window._lang='no';

      // Med FLERE emner skal flertallsformen fortsatt brukes — ellers har vi bare
      // byttet den ene feilen mot den motsatte.
      S.method='standard'; S.mel=500; _q10Memo={k:null,v:null};
      const flere=stepsForAnchor(new Date(2026,7,7,10,0));
      const antallFlere=pc().count;
      const brukerFlertall=flere.some(s=>FLERTALL.test((s.desc||'')+(s.tip||'')));

      // 2) «standardmetodens ca. X» må følge rtM(240) ved enhver romtemperatur.
      const tider=[];
      for(const temp of [18,22,28]){
        S.method='kveld'; S.type='napoletana'; S.mel=500; S.kveldH=10; S.temp=temp;
        S.cold=24; S.fridgeC=3; S.oven='pizza'; S.mode='start'; _q10Memo={k:null,v:null};
        const st=stepsForAnchor(new Date(2026,7,7,10,0));
        const why=(st.find(s=>s.title.includes('Ta ut og temperer'))||{}).why||'';
        // Standardmetodens FAKTISKE benketid ved samme romtemperatur.
        S.method='standard'; _q10Memo={k:null,v:null};
        const s2=stepsForAnchor(new Date(2026,7,7,10,0));
        const ut=s2.find(x=>x.title.includes('Ta ut av kjøleskap'));
        const stek=s2[s2.length-1];
        const faktisk=Math.round((stek.at-ut.at)/60000);
        tider.push({temp, why, faktisk, nevner:why.includes(fmtDur(faktisk)),
                    harGammeltTall:/standardmetodens 4 timer/.test(why)});
      }
      const tallFølgerFunksjonen = tider.every(t=>t.nevner && !t.harGammeltTall);

      Object.assign(S,saved); window._lang='no'; _q10Memo={k:null,v:null};
      return {ingenFlertallVedEtt:funn.length===0, funn:funn.slice(0,10),
              antallFlere, brukerFlertall, tallFølgerFunksjonen,
              tider:tider.map(t=>({temp:t.temp,faktisk:t.faktisk,nevner:t.nevner}))};
    }""")
    ok121 = all(r121.get(k) for k in
                ['ingenFlertallVedEtt', 'brukerFlertall', 'tallFølgerFunksjonen'])
    results.append(('step_texts_match_ball_count_and_cite_real_bench_time', ok121, r121))

    # v0.744: tre funn til fra en ekstern gjennomgang, denne gang av en
    # New York-plan (160g mel, 63% hydrering, Kveldsdeig 24t, pizzaovn).
    #  1) Gjæren sto UTENFOR deigvekta for alle metoder unntatt Mania, så
    #     ingredienslista summerte ikke til emnevekten planen selv oppga
    #     (160+101+3,2+3+0,32 = 267,52, appen skrev 267).
    #  2) Kveldsdeigens «hvorfor» sa «Kald heving over 5–15 timer» mens KOPTS
    #     tilbyr opptil 24 — velger du 24t motsa forklaringen sin egen overskrift.
    #  3) New York i pizzaovn begrunnet temperaturtaket med «sukkeret i deigen».
    #     v0.724 fjernet nettopp sukkeret for pizzaovn, så teksten viste til en
    #     ingrediens oppskriften ikke inneholder — og taket på 350°C motsa tipset
    #     rett under, som ber deg justere opp mot 350–370°C.
    r122 = page.evaluate("""() => {
      const saved={...S};
      const sett=(t,m,mel,ovn,extra)=>{ S.type=t; S.method=m; S.mel=mel; S.hydro=63;
        S.cold=24; S.temp=22; S.fridgeC=3; S.oven=ovn; S.gjaer='torr'; S.mode='start';
        S.kveldH=10; S.hurtigH=4; S.poolishH=14; S.bigaH=18; S.gjaertest=false;
        Object.assign(S, extra||{}); _q10Memo={k:null,v:null}; };

      // 1) Emnevekten må være summen av det ingredienslista faktisk oppgir,
      //    for HVER metode — ikke bare for Mania, som alltid har talt gjæren med.
      const vektAvvik=[];
      for(const t of ['napoletana','newyork','langpanne','chicago'])
      for(const m of ['standard','poolish','biga','kveld','hurtig','mania'])
      for(const mel of [160,200,500,800]){
        sett(t,m,mel,'vanlig');
        const r=recipeFor(), p=pc();
        // Mania har sin egen oppskrift; sammenlign mot recipeFor uansett, som er
        // den ENE ingredienskilden alle flater leser (F17).
        const sum=r.flour+r.water+r.salt+(r.oil||0)+(r.butter||0)+(r.sugar||0)+(r.yDry||0);
        if(Math.abs(p.totalDough-Math.round(sum))>0)
          vektAvvik.push(`${t}/${m}/${mel}: deigvekt ${p.totalDough} mot sum ${Math.round(sum)}`);
      }

      // 2) Kveldsdeigens forklaring må oppgi den valgte kjøletida, ikke et fast spenn.
      const kveldAvvik=[];
      for(const kh of KOPTS.map(o=>o.h)){
        sett('napoletana','kveld',500,'vanlig',{kveldH:kh});
        const st=stepsForAnchor(new Date(2026,7,7,10,0));
        const s=st.find(x=>x.title.includes('Kjøleskapsheving'))||{};
        const why=s.why||'';
        if(!why.includes(String(kh))) kveldAvvik.push(`${kh}t: «${why.slice(0,60)}»`);
        if(/5–15 timer/.test(why)) kveldAvvik.push(`${kh}t: fast spenn står igjen`);
      }

      // 3) Ingen steketekst får vise til sukker når oppskriften ikke har noe —
      //    og beskrivelsen må ikke sette et tak tipset rett under bryter.
      const sukkerAvvik=[], takAvvik=[];
      for(const t of ['napoletana','newyork','langpanne','chicago'])
      for(const ovn of ['vanlig','pizza']){
        sett(t,'standard',500,ovn);
        const r=recipeFor();
        const st=stepsForAnchor(new Date(2026,7,7,10,0));
        const stek=st[st.length-1];
        const tekst=(stek.desc||'')+' '+(stek.tip||'');
        if(!r.sugar && /sukker|sugar/i.test(tekst))
          sukkerAvvik.push(`${t}/${ovn}: nevner sukker, oppskriften har ${r.sugar}g`);
        // Et «kan brenne over N°C» i desc må ikke stå mot en anbefaling om å gå
        // høyere enn N i tipset.
        const tak=/over (\\d{3})°C/.exec(stek.desc||'');
        if(tak){
          const grense=Number(tak[1]);
          const anbefalt=[...(stek.tip||'').matchAll(/(\\d{3})[–-](\\d{3})°C/g)].map(x=>Number(x[2]));
          if(anbefalt.some(a=>a>grense))
            takAvvik.push(`${t}/${ovn}: desc sier maks ${grense}, tips anbefaler ${Math.max(...anbefalt)}`);
        }
      }

      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {vektStemmer:vektAvvik.length===0, vektAvvik:vektAvvik.slice(0,6),
              kveldStemmer:kveldAvvik.length===0, kveldAvvik:kveldAvvik.slice(0,6),
              ingenFalsktSukker:sukkerAvvik.length===0, sukkerAvvik,
              ingenSelvmotsigendeTak:takAvvik.length===0, takAvvik};
    }""")
    ok122 = all(r122.get(k) for k in
                ['vektStemmer', 'kveldStemmer', 'ingenFalsktSukker', 'ingenSelvmotsigendeTak'])
    results.append(('dough_weight_sums_and_oven_text_matches_recipe', ok122, r122))

    # v0.745: gjærtesten var usynlig utenfor Mer-fanen. Bryteren står der, men
    # gjærmengden endres i Tidsplan og Planlegging — og der sto det bare «0.48g
    # tørrgjær», som leses som et helt vanlig tall. En glemt test er dermed en
    # STILLE feil: appen gir deg 58% mindre gjær og sier ikke fra. Samme
    # resonnement som pizzatid-banneret, og samme krav:
    #  - merket vises der virkningen er (begge faner), ikke bare der bryteren er
    #  - det oppgir BEGGE tallene, ellers vet du ikke hva du sammenligner med
    #  - det har veien ut
    #  - og det maser IKKE i en metode testen ikke rører
    r123 = page.evaluate("""() => {
      const saved={...S};
      window._planChosen=true; setLayout('mob');
      const sett=(m,på)=>{ S.method=m; S.type='napoletana'; S.mel=500; S.hydro=65;
        S.cold=24; S.temp=22; S.fridgeC=3; S.oven='pizza'; S.gjaer='torr';
        S.mode='start'; S.gjaertest=på; _q10Memo={k:null,v:null}; };
      const synlig=fane=>{
        mobShowTab(fane);
        const el=document.getElementById('mob-'+fane);
        if(!el) return '';
        return [...el.querySelectorAll('.js-gjaertest-banner')]
                 .filter(n=>n.offsetParent!==null).map(n=>n.textContent).join(' ');
      };
      // Testen PÅ og metoden berøres → merke i begge faner, med begge tall.
      sett('poolish',true);
      const plan=synlig('plan'), wiz=synlig('settings');
      const nå=recipeFor().yDry;
      const før=recipeWithoutGjaertest().yDry;
      const beggeTall = t=>t.includes(String(nå)) && t.includes(String(før));
      const påBeggeFaner = beggeTall(plan) && beggeTall(wiz);
      const harVeiUt = /Slå av|Turn off/.test(plan) && /Slå av|Turn off/.test(wiz);

      // Testen AV → ingen merker noe sted.
      sett('poolish',false);
      const avPlan=synlig('plan'), avWiz=synlig('settings');
      const tierNårAv = avPlan.trim()==='' && avWiz.trim()==='';

      // Testen PÅ, men Langtidsdeig rører den ikke → heller ingen merker.
      // Et merke som står og maser der ingenting er endret, lærer folk å overse det.
      sett('standard',true);
      const stdPlan=synlig('plan'), stdWiz=synlig('settings');
      const tierNårUberørt = stdPlan.trim()==='' && stdWiz.trim()==='';

      // v0.748: statuslinja i Mer-panelet svarer på det SAMME spørsmålet i alle
      // metoder — «hva er gjæren min nå?» — i stedet for å melde fra om at det
      // ikke skjedde noe. «Ingen endring akkurat nå» var skrevet fra kodens
      // synsvinkel: en verdi ble ikke endret. Den som nettopp huket av en boks
      // har ikke noe «før» i hodet, og lurer bare på om bryteren gjør noe.
      const panel=()=>{ mobShowTab('tips'); renderGjaertest();
        const el=document.getElementById('mob-gjaertest-wrap');
        return el?el.innerText:''; };
      const status={};
      for(const m of ['standard','mania','hurtig','poolish','biga','kveld']){
        sett(m,true);
        const txt=panel(), tall=recipeFor().yDry;
        status[m]={tall, viserTallet:txt.includes(String(tall))};
      }
      const viserAlltidGjæren=Object.keys(status).every(m=>status[m].viserTallet);

      // Etiketten må ramse opp metodene testen GJELDER. Det er den som gjør at
      // ingen boks trenger å forklare hvorfor det ikke skjedde noe i de andre:
      // står du i Langtidsdeig og etiketten sier Poolish, Biga og Kveldsdeig,
      // så har du allerede svaret.
      sett('standard',true);
      const etikett=panel();
      const nevnerDeTre=Object.keys(METHODS).filter(methodAllowsYeastTest)
        .every(m=>etikett.includes(mN(m)));

      // v0.762: uten et valgt oppsett skal panelet IKKE oppgi et gramtall.
      // «1,13g som vanlig» er da standardverdiene — 500g napoletana — og ikke
      // brukerens gjærmengde. Mer-fanen er nåbar før man har valgt noe.
      sett('poolish',true); window._planChosen=false;
      const utenValg=panel();
      window._planChosen=true;
      const tierOmGramUtenValg = !/\d+([.,]\d+)?g/.test(utenValg)
                              && /Slår inn når du har valgt/.test(utenValg);

      // v0.828: Kveldsdeig er ute av registeret, saa retningen er entydig
      // nedover — og beskrivelsen skal IKKE lenger love mer gjaer til kveld.
      // (Foer v0.828 krevde denne begge retninger, fordi kveld pekte opp.)
      sett('poolish',true);
      const beskr=panel();
      const sierBeggeRetninger = /mindre gjær/.test(beskr) && !/gir det mer/.test(beskr)
                              && !/Kveldsdeig gir det mer/.test(beskr);

      // Ingen elting er det ene hullet etiketten IKKE kan tette: den sier at
      // Poolish er med, men testen virker likevel ikke. Den ene ekte
      // overraskelsen — og den eneste som fortsatt fortjener en begrunnelse.
      sett('poolish',true); S.type='ingenelting'; _q10Memo={k:null,v:null};
      const ieTxt=panel();
      const forklarerIngenElting=/Ingen elting har fast|No-knead has a fixed/.test(ieTxt);

      Object.assign(S,saved); _q10Memo={k:null,v:null};
      try{ mobShowTab('plan'); }catch(e){}
      return {påBeggeFaner, harVeiUt, tierNårAv, tierNårUberørt,
              viserAlltidGjæren, nevnerDeTre, forklarerIngenElting, status,
              tierOmGramUtenValg, sierBeggeRetninger,
              nå, før, planTekst:plan.trim().slice(0,90)};
    }""")
    ok123 = all(r123.get(k) for k in
                ['påBeggeFaner', 'harVeiUt', 'tierNårAv', 'tierNårUberørt',
                 'viserAlltidGjæren', 'nevnerDeTre', 'forklarerIngenElting',
                 'tierOmGramUtenValg', 'sierBeggeRetninger'])
    results.append(('yeast_test_is_visible_where_it_changes_the_yeast', ok123, r123))

    # v0.746: «Start ny deig» slo av gjærtesten i det stille. doReset() gjør
    # Object.assign(S,DEF) OG sletter pizzaSetup, så både gjaertest og favMethod
    # forsvant permanent. For gjærtesten var det direkte ødeleggende: hele poenget
    # er å bake flere deiger med samme innstilling og sammenligne terningkastene —
    # stiller bakst nr. 2 seg tilbake, er den ikke lenger et testbakst, og
    # sammenligningen er verdiløs uten at noe har sagt fra.
    # Deigfeltene skal derimot FORTSATT nullstilles; det er hele poenget med knappen.
    r124 = page.evaluate("""() => {
      const saved={...S};
      const lagret=localStorage.getItem('pizzaPrefs');
      window._planChosen=true; setLayout('mob');

      // Sett preferansene, og gjør deigfeltene tydelig ulike DEF.
      S.gjaertest=true; S.favMethod='poolish'; savePrefs();
      S.mel=800; S.hydro=72; S.type='newyork'; S.method='biga'; S.cold=72;
      _q10Memo={k:null,v:null};

      doReset();

      const prefOverlevde = S.gjaertest===true && S.favMethod==='poolish';
      // Deigen SKAL være nullstilt — knappen ville vært meningsløs ellers.
      const deigNullstilt = ['mel','hydro','type','method','cold']
        .every(k=>S[k]===DEF[k]);
      // Og preferansen må ligge i sin egen nøkkel, ikke bare i minnet — det er
      // den som overlever en reload, siden doReset sletter pizzaSetup.
      let iEgenNokkel=false;
      try{ const p=JSON.parse(localStorage.getItem('pizzaPrefs'));
           iEgenNokkel = p && p.gjaertest===true && p.favMethod==='poolish'; }catch(e){}

      // Av skal også overleve: slår du testen AV, skal den ikke komme tilbake.
      S.gjaertest=false; savePrefs(); S.mel=800; doReset();
      const avOverlevdeOgsa = S.gjaertest===false && S.mel===DEF.mel;

      Object.assign(S,saved); _q10Memo={k:null,v:null};
      if(lagret===null) localStorage.removeItem('pizzaPrefs');
      else localStorage.setItem('pizzaPrefs',lagret);
      return {prefOverlevde, deigNullstilt, iEgenNokkel, avOverlevdeOgsa};
    }""")
    ok124 = all(r124.get(k) for k in
                ['prefOverlevde', 'deigNullstilt', 'iEgenNokkel', 'avOverlevdeOgsa'])
    results.append(('new_dough_resets_the_dough_but_keeps_preferences', ok124, r124))

    # v0.749: instruksjonen copyP() legger foran planen. Begge de eksterne
    # gjennomgangene vi har fått åpnet med avrunding — «267.52 mot 267»,
    # «63.125% ikke 63%» — og dyttet de ekte funnene (emnevekten, sukkeret som
    # ble sitert uten å finnes) nedover i lista. Pirk som drukner de store
    # funnene er verre enn å la det ligge.
    #
    # Instruksjonen har nå to deler med hver sin regel, og de MÅ holdes fra
    # hverandre: del 1 dømmer bare mot dokumentet selv (det er den regelen som
    # hindrer «napoletana bør ligge på 60–65 % hydrering» når brukeren valgte
    # 70), del 2 sammenligner utad og er informasjon, ikke feilmeldinger.
    #
    # Og: avrundingsregelen må beholde unntaket sitt. En 1 %-grense uten unntak
    # ville slått av nettopp det vi leter etter — samme størrelse oppgitt med to
    # ulike verdier er en motsigelse selv om spriket er 0,1 %.
    r125 = page.evaluate("""() => {
      const saved={...S};
      const hent=lang=>{
        window._lang=lang;
        S.method='poolish'; S.type='napoletana'; S.mel=500; S.hydro=65;
        S.cold=24; S.temp=22; S.fridgeC=3; S.oven='pizza'; S.gjaer='torr';
        S.mode='start'; S.gjaertest=false; _q10Memo={k:null,v:null};
        let fanget='';
        try{ if(!navigator.clipboard) Object.defineProperty(navigator,'clipboard',{value:{},configurable:true});
             navigator.clipboard.writeText=t=>{fanget=t;return Promise.resolve();}; }catch(e){}
        try{ copyP(stepsForAnchor(new Date(2027,2,3,10,0))); }catch(e){ fanget='ERR:'+e; }
        return fanget;
      };
      const no=hent('no'), en=hent('en');
      window._lang='no';
      Object.assign(S,saved); _q10Memo={k:null,v:null};

      const harToDeler = /DEL 1 — INTERN SJEKK/.test(no) && /DEL 2 — SAMMENLIGNING/.test(no)
                      && /PART 1 — INTERNAL CHECK/.test(en) && /PART 2 — COMPARISON/.test(en);
      // Del 1 må fortsatt forby normvurdering — ellers gjør del 2 hele del 1 verdiløs.
      const del1ErLukket = /ikke mot bransjenormer eller antatt praksis/.test(no)
                        && /not against industry norms or assumed practice/.test(en);
      // Del 2 må si at avvik IKKE er feil, og oppgi kildene sine.
      const del2ErValgIkkeFeil = /Avvik her er ikke feil — de er valg/.test(no)
                              && /not errors — they are choices/.test(en)
                              && /Oppgi hvilke du sammenligner med/.test(no);
      // Avrundingsregelen, og unntaket som gjør den trygg.
      const harAvrundingsregel = /Avrunding er ikke feil/.test(no) && /under 1 ?%/.test(no)
                              && /Rounding is not an error/.test(en);
      const harUnntaket = /SAMME størrelse oppgitt med to ulike verdier/.test(no)
                       && /SAME quantity is given with two different values/.test(en);
      const harRekkefølge = /som faktisk endrer deigen øverst/.test(no)
                         && /actually changes the dough first/.test(en);
      return {harToDeler, del1ErLukket, del2ErValgIkkeFeil, harAvrundingsregel,
              harUnntaket, harRekkefølge, no, en};
    }""")

    # review_plans.py sender kopien videre til en modell UTEN nettilgang. Ville
    # «søk opp lignende oppskrifter på nett» fulgt med, fikk vi oppdiktede
    # sammenligninger i den automatiske gjennomgangen. Innledningen må klippes
    # vekk — og klippet må treffe på den EKTE copyP-teksten, ikke på et
    # konstruert eksempel.
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import review_plans
    strippet = review_plans.uten_instruksjon(r125['no'])
    r125['klippetTreffer'] = strippet.startswith('UltimatePizza v')
    r125['ingenNettinstruksIgjen'] = ('på nett' not in strippet
                                      and 'DEL 2' not in strippet
                                      and 'DEL 1' not in strippet)
    # Og klippet må ikke spise av selve planen.
    r125['planenErIntakt'] = 'PIZZAPLAN' in strippet and 'TIDSPLAN' in strippet
    r125.pop('no', None); r125.pop('en', None)
    ok125 = all(r125.get(k) for k in
                ['harToDeler', 'del1ErLukket', 'del2ErValgIkkeFeil', 'harAvrundingsregel',
                 'harUnntaket', 'harRekkefølge', 'klippetTreffer',
                 'ingenNettinstruksIgjen', 'planenErIntakt'])
    results.append(('copy_instruction_ranks_findings_and_survives_stripping', ok125, r125))

    # v0.750: en gjennomgang stusset på at kjøleskapssteget sa «ca. 1,3 døgn».
    # Den meldte det som et avrundingssprik — det var det ikke; 1905 min er
    # 1,32 døgn, og det står «ca.». Det ekte problemet er enheten. Resten av
    # planen snakker timer hele veien — «ca. 51 timer», «ca. 14 timer», «ca. 4
    # timer», og valgene i COLD_OPTS heter «24/48/72 timer» — og så dukker det
    # opp desimaldøgn på det lengste og viktigste steget, der det krever
    # hoderegning før det betyr noe.
    #
    # Kravet: ingen varighet i døgn, og lange varigheter i hele timer. «31,8
    # timer» er falsk presisjon på en gjæring som uansett styres av hvordan
    # deigen ser ut. Halvtimen beholdes bare der den betyr noe (under 6 timer).
    #
    # NB: kjøleskapssteget er IKKE det samme tallet som COLD_OPTS-etiketten —
    # 48 timer er form→stek, og kjøledelen er de 43,75 som blir igjen når
    # benktida er trukket fra. Det er to ulike størrelser, ikke en motsigelse.
    r126 = page.evaluate("""() => {
      const saved={...S};
      window._lang='no'; window._planChosen=true; setLayout('mob');
      const ut={};
      let ingenDøgn=true, ekkoStemmer=true;  // ekko: sagt varighet == faktisk varighet
      for(const cold of COLD_OPTS.map(o=>o.h)){
        S.method='poolish'; S.type='napoletana'; S.mel=500; S.hydro=65;
        S.cold=cold; S.temp=22; S.fridgeC=4; S.oven='pizza'; S.gjaer='torr';
        S.mode='start'; S.gjaertest=false; _q10Memo={k:null,v:null};
        const st=stepsForAnchor(new Date(2027,2,3,10,0));
        const alt=st.map(s=>[s.desc,s.why,s.tip,...(s.substeps||[])].join(' ')).join(' ');
        if(/døgn/.test(alt)) ingenDøgn=false;
        // Og varigheten steget OPPGIR må være den det faktisk VARER.
        const kald=st.find(s=>stepLoc(s)==='kjol' && s.dur>=60);
        const sier = kald ? (kald.desc||'').includes(fmtDur(kald.dur)) : false;
        if(!sier) ekkoStemmer=false;
        ut[cold]={dur:kald?kald.dur:null, sagt:kald?fmtDur(kald.dur):null};
      }
      // Korte varigheter beholder halvtimen — der betyr den noe.
      const kort = fmtDur(150)==='2,5 timer' && fmtDur(45)==='45 min' && fmtDur(60)==='1 time';
      // Lange runder til hele timer: «31,8 timer» er falsk presisjon.
      const lang = fmtDur(1905)==='32 timer' && fmtDur(1440)==='24 timer'
                && fmtDur(4320)==='72 timer';
      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {ingenDøgn, ekkoStemmer, kort, lang, ut};
    }""")
    ok126 = all(r126.get(k) for k in ['ingenDøgn', 'ekkoStemmer', 'kort', 'lang'])
    results.append(('durations_stated_in_hours_and_match_actual_step_length', ok126, r126))

    # v0.751: «Del» ved siden av «Kopier». På iPhone var kopiering bare halve
    # jobben — du måtte forlate appen, åpne Claude, holde inne og lime. iOS
    # kaster PWA-er ut av minnet, så turen ut kan koste deg planen du så på.
    #
    # Fire krav, og det første er det viktigste:
    #  - delt tekst == kopiert tekst. Deles planen UTEN sjekk-instruksjonen,
    #    leses den som en vanlig oppskrift, og hele hensikten med å sende den
    #    et sted faller bort.
    #  - bare `text` i share-kallet. Deler man `title` i tillegg, plukker
    #    enkelte mål på iOS bare det ene — og da er planen borte.
    #  - avbrutt deling (AbortError) er IKKE en feil og skal ikke gjøre noe.
    #    En ekte feil skal derimot falle tilbake til utklippstavla, ikke
    #    forsvinne i stillhet.
    #  - kvitteringen står på knappen du faktisk trykket på. Før het den
    #    «cbtn», og bare PC-en hadde den — på mobil skjedde ingenting synlig.
    r127 = page.evaluate("""async () => {
      const pust=()=>new Promise(r=>setTimeout(r,0));
      const saved={...S};
      window._lang='no'; window._planChosen=true; setLayout('mob');
      S.method='poolish'; S.type='napoletana'; S.mel=500; S.hydro=65; S.cold=24;
      S.temp=22; S.fridgeC=4; S.oven='pizza'; S.gjaer='torr'; S.mode='start';
      S.gjaertest=false; _q10Memo={k:null,v:null};
      const steg=stepsForAnchor(new Date(2027,2,3,10,0));

      let kopiert='';
      if(!navigator.clipboard) Object.defineProperty(navigator,'clipboard',{value:{},configurable:true});
      navigator.clipboard.writeText=t=>{kopiert=t;return Promise.resolve()};

      // --- delt tekst == kopiert tekst, og bare `text` sendes ---
      let delt=null;
      const ekteShare=navigator.share, ekteCan=navigator.canShare;
      Object.defineProperty(navigator,'share',{value:d=>{delt=d;return Promise.resolve()},configurable:true});
      Object.defineProperty(navigator,'canShare',{value:()=>true,configurable:true});
      sharePlan(steg);
      copyP(steg);
      const sammeTekst = delt && delt.text===kopiert && kopiert.length>500;
      const barePåText = delt && Object.keys(delt).join(',')==='text';
      const delerInstruksjonen = !!(delt && /DEL 1 — INTERN SJEKK/.test(delt.text)
                                       && /DEL 2 — SAMMENLIGNING/.test(delt.text));

      // --- avbrutt deling gjør ingenting; ekte feil faller tilbake til kopi ---
      kopiert='';
      Object.defineProperty(navigator,'share',{value:()=>Promise.reject(
        Object.assign(new Error('avbrutt'),{name:'AbortError'})),configurable:true});
      sharePlan(steg); await pust();
      const avbruttGjørIngenting = kopiert==='';

      // En ekte feil skal IKKE forsvinne i stillhet — planen kommer ut på
      // utklippstavla i stedet, med nøyaktig samme tekst.
      Object.defineProperty(navigator,'share',{value:()=>Promise.reject(
        Object.assign(new Error('nekta'),{name:'NotAllowedError'})),configurable:true});
      sharePlan(steg); await pust();
      const ektefeilFallerTilbake = kopiert.length>500 && /DEL 1 — INTERN SJEKK/.test(kopiert);

      // --- v0.756: knappen er TATT UT ---
      // Meldt inn: appen henger etter bruk på iPhone. Lar seg ikke reprodusere
      // i Chromium (share som resolver, avbryter, nekter og aldri svarer gir
      // alle en app som fortsatt virker), så mekanismen er sannsynligvis
      // iOS-spesifikk — standalone PWA med service worker, der deling
      // bakgrunner appen. Funksjonene over blir stående og testet, slik at de
      // ikke råtner mens knappen er borte, men den skal ikke tegnes før noen
      // har bekreftet på en ekte iPhone at deling ikke etterlater appen død.
      const medDel=planBottomActionsHTML();
      Object.defineProperty(navigator,'share',{value:undefined,configurable:true});
      Object.defineProperty(navigator,'canShare',{value:undefined,configurable:true});
      const delKnappErUte = !/sharePlan\(/.test(medDel);

      // --- kvittering på knappen man trykket på, og etiketten kommer tilbake ---
      const d=document.createElement('div');
      d.innerHTML='<button><span>📋</span>Kopier</button>';
      const b=d.firstChild;
      kvitter(b,'✓ Kopiert!');
      const kvittererPåKnappen = b.textContent==='✓ Kopiert!';
      // Og etiketten som kommer TILBAKE må være knappens egen. Den gamle koden
      // skrev tilbake «📋 Kopier tidsplan» på en knapp som het «📋 Kopier», så
      // etiketten drev permanent etter første trykk. Her lar vi timeren gå.
      await new Promise(r=>setTimeout(r,2100));
      const etikettKommerTilbake = b.innerHTML==='<span>📋</span>Kopier';

      Object.defineProperty(navigator,'share',{value:ekteShare,configurable:true});
      Object.defineProperty(navigator,'canShare',{value:ekteCan,configurable:true});
      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {sammeTekst, barePåText, delerInstruksjonen, avbruttGjørIngenting,
              ektefeilFallerTilbake, delKnappErUte, kvittererPåKnappen,
              etikettKommerTilbake, lengde:kopiert.length};
    }""")
    ok127 = all(r127.get(k) for k in
                ['sammeTekst', 'barePåText', 'delerInstruksjonen', 'avbruttGjørIngenting',
                 'ektefeilFallerTilbake', 'delKnappErUte', 'kvittererPåKnappen',
                 'etikettKommerTilbake'])
    results.append(('share_sends_the_same_text_copy_does', ok127, r127))

    # v0.752: poolish-vinduet. En gjennomgang antydet at 50 % av melet i
    # poolishen gir dårlig sikkerhetsmargin, og at 20–30 % ville vært tryggere.
    # Målt går det MOTSATT vei: all gjæren ligger i poolishen, så halverer du
    # melet der uten å flytte gjær, nesten fordobler du konsentrasjonen
    # (0,34 % → 0,57 %). Poolishen topper tidligere og faller tidligere.
    # Andelen er altså ikke marginspaken.
    #
    # Det ekte hullet er temperaturen: gjærmengden i poolishen er den SAMME
    # ved 18 og 26 grader, og timeplanen setter av like mange timer uansett —
    # mens appens egen Q10-modell sier at 14t ved 22°C tilsvarer 19,5t ved 18°C
    # og 10t ved 26°C. På et varmt kjøkken står poolishen fire timer for lenge
    # etter planen, topper og faller sammen. DET er «nesten for slapp».
    #
    # Her endres ikke ett gram — bare hva planen tør si. Kravene:
    #  - vinduet regnes med SAMME Q10 som fermentLoadHours(), ikke en ny modell
    #  - varmt kjøkken → kortere, kaldt → lengre, og retningen må stemme
    #  - ved 22°C skal den TIE. En setning som gjentar planen lærer folk å
    #    hoppe over teksten.
    #  - kald poolish tier også: kjøleskapet gjør vinduet så bredt at en time
    #    fra eller til ikke betyr noe
    #  - den må si hvordan man kjenner igjen at den har gått for langt.
    #    Fallende midte er den eneste beskjeden som ikke kan feiltolkes som
    #    «trenger litt mer tid».
    r128 = page.evaluate("""() => {
      const saved={...S};
      window._lang='no'; window._planChosen=true; setLayout('mob');
      const sett=temp=>{ S.method='poolish'; S.type='napoletana'; S.mel=500;
        S.hydro=65; S.cold=48; S.temp=temp; S.fridgeC=3; S.oven='pizza';
        S.gjaer='torr'; S.mode='start'; S.poolishH=14; S.poolishCold=false;
        S.poolishPauseH=0; S.gjaertest=false; _q10Memo={k:null,v:null}; };
      const tips=()=>{ const st=stepsForAnchor(new Date(2027,2,3,10,0));
                       return st[0].tip||''; };

      // Vinduet må komme fra samme Q10 som gjæringsbelastningen — ikke en
      // parallell modell som kan sprike fra den.
      let sammeModell=true;
      for(const t of [18,20,24,26]){
        sett(t);
        const v=poolishWindowHours();
        const fasit=14/Math.pow(Q10,(t-Q10_REF_C)/10);
        if(!v || Math.abs(v.ekte-Math.round(fasit*2)/2)>0.001) sammeModell=false;
      }

      sett(26); const varm=tips();
      sett(18); const kald=tips();
      sett(22); const nøytral=tips();
      // Kald poolish: to lag stopper den — teksten (kald gren av
      // poolishRestText) og selve modellen. Teksten alene ville skjult at
      // vakten i poolishWindowHours() var borte, så begge sjekkes.
      sett(26); S.poolishCold=true; _q10Memo={k:null,v:null};
      const kjøleskap=tips();
      const kaldPoolishGirIkkeVindu = poolishWindowHours()===null;

      const varmSierKortere = /går det fortere/.test(varm) && /10 timer/.test(varm);
      const kaldSierLengre  = /går det saktere/.test(kald) && /19,5 timer/.test(kald);
      const tierVed22 = !/går det (fortere|saktere)/.test(nøytral);
      const kaldPoolishTier = !/går det (fortere|saktere)/.test(kjøleskap);
      const harFalletegn = /midten begynt å synke/.test(varm);
      // Retningen må stemme: varmt kjøkken kan ikke gi LENGRE tid enn kaldt.
      sett(26); const a=poolishWindowHours().ekte;
      sett(18); const b=poolishWindowHours().ekte;
      const retningStemmer = a < 14 && b > 14 && a < b;

      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {sammeModell, varmSierKortere, kaldSierLengre, tierVed22,
              kaldPoolishTier, kaldPoolishGirIkkeVindu, harFalletegn,
              retningStemmer, ved26:a, ved18:b};
    }""")
    ok128 = all(r128.get(k) for k in
                ['sammeModell', 'varmSierKortere', 'kaldSierLengre', 'tierVed22',
                 'kaldPoolishTier', 'kaldPoolishGirIkkeVindu', 'harFalletegn',
                 'retningStemmer'])
    results.append(('poolish_window_follows_room_temperature', ok128, r128))

    # v0.753: natt-varselet tilbød knapper som ikke løste noe.
    #
    # To feil i samme kode. (1) «🔍 Finn beste kombinasjon» ble tegnet når
    # prefWorks && coldWorks — et vilkår som aldri så på modus — mens
    # findBestWeekendCombo() åpnet med `if(S.mode!=='end') return null`. I
    # «begynn nå» gjorde knappen derfor INGENTING. Ikke engang en feilmelding.
    # (2) leverMovesStep() svarte på «flytter spaken steget», ikke «finnes det
    # en verdi som får det UT». Målt på et vanlig oppsett løste bare 1 av 5
    # poolish-verdier natt-konflikten — knappen sendte deg til en bryter der
    # fire av fem valg var feil, uten å si hvilket.
    #
    # Kravene nå:
    #  - en kandidat godtas bare hvis HELE planen blir konfliktfri. En verdi som
    #    redder dette steget og dytter et annet inn i natta, har flyttet
    #    problemet, ikke løst det — og da ville knappen løyet.
    #  - hovedknappen sier hvor steget havner og hva som endres
    #  - den UTFØRER endringen, og kvitteringen har angre
    #  - «Finn beste kombinasjon» må svare i begge moduser
    r129 = page.evaluate("""() => {
      const saved={...S};
      window._lang='no'; window._planChosen=true; setLayout('mob');
      const sett=mode=>{ S.method='poolish'; S.type='napoletana'; S.mel=500;
        S.hydro=65; S.cold=48; S.temp=22; S.fridgeC=3; S.oven='pizza';
        S.gjaer='torr'; S.poolishH=14; S.poolishCold=false; S.poolishPauseH=0;
        S.mode=mode; S.gjaertest=false; _q10Memo={k:null,v:null}; };

      // (1) Den døde knappen: søket må svare i «begynn nå», ikke bare bakover.
      sett('start');
      const finnerIStart = findBestWeekendCombo()!==null;

      // (2) Utveien må gjøre HELE planen konfliktfri, ikke bare dette steget.
      // v0.761: FAST anker. Første versjon leste mobGetAnchor('s'), som alltid
      // returnerer `new Date()` — start-modus er live «nå» ved design. Da flyttet
      // hvilket steg som havnet i natta seg med klokka, og på tider av døgnet der
      // konflikten traff FØRSTE steg gikk testen rød: det steget ligger på
      // starttidspunktet og kan ikke flyttes av noen spak. Testen var altså
      // tidsavhengig, ikke gal på appen. 08:00 gir en konflikt på «Form emner»
      // som spakene faktisk kan løse — det er DEN egenskapen som skal testes.
      sett('start'); mobGen();
      const anchor=new Date(2027,2,3,8,0);
      const steg=stepsForAnchor(anchor);
      let konflikt=null;
      for(const s of steg){
        if(s.passive && !s.needsPresence) continue;
        let at=s.at; if(!(at instanceof Date)) at=new Date(at);
        if(ACTIVE_STEP_TIME_WINDOWS.find(w=>w.test(at.getHours(),at.getMinutes(),at.getDay()))){ konflikt=s; break; }
      }
      const esc = konflikt ? stepEscapePlan(konflikt.title, anchor) : null;
      let heleplanenBlirRen=false, endrerNoe=false;
      if(esc){
        const før=S[esc.field];
        endrerNoe = esc.value!==før;
        S[esc.field]=esc.value;
        heleplanenBlirRen = !planHasConflict(stepsForAnchor(anchor));
        S[esc.field]=før;
      }

      // En verdi som bare FLYTTER steget skal ikke godtas. Her tvinges en
      // kandidatliste der ingen verdi rydder planen — da må svaret bli null.
      sett('start');
      const umuligeVerdier=leverEscape('poolishH',[S.poolishH], konflikt?konflikt.title:'x', anchor);
      const avviserUendret = umuligeVerdier===null;

      // (3) Utfør + angre.
      sett('start'); mobGen();
      let utførte=false, angret=false;
      if(esc){
        const før=S[esc.field];
        applyStepEscape(esc.field, esc.value);
        utførte = S[esc.field]===esc.value && /undoStepEscape\(\)/.test(escapeReceiptHTML());
        undoStepEscape();
        angret = S[esc.field]===før && escapeReceiptHTML()==='';
      }

      Object.assign(S,saved); _q10Memo={k:null,v:null};
      return {finnerIStart, harKonflikt:!!konflikt, harUtvei:!!esc,
              heleplanenBlirRen, endrerNoe, avviserUendret, utførte, angret,
              steg:konflikt?konflikt.title:null,
              utvei:esc?{felt:esc.field, verdi:esc.value}:null};
    }""")
    ok129 = all(r129.get(k) for k in
                ['finnerIStart', 'harKonflikt', 'harUtvei', 'heleplanenBlirRen',
                 'endrerNoe', 'avviserUendret', 'utførte', 'angret'])
    results.append(('night_warning_offers_a_fix_that_actually_works', ok129, r129))

    # F30 trinn 1 (v0.790): appen brukte fagord den aldri forklarte. Maalt over
    # matrisen: «emne» 275 ganger, «gluten» 106, «oven spring» 30, «autolyse» 20
    # - ingen av dem definert noe sted. Ordlista i guide.js retter det.
    #
    # En ordliste raatner i stillhet: tekstene endres, oppslagene blir staaende.
    # Denne holder den aerlig i BEGGE retninger - ingen doede oppslag, og ingen
    # kjente fagord i stegtekstene uten oppslag. Vaktlista bor i TESTEN, ikke i
    # guide.js, slik at den ikke kan gaas rundt ved aa redigere ordlista.
    r157 = page.evaluate("""() => {
      const saved={method:S.method,type:S.type,oven:S.oven,mode:S.mode,mel:S.mel,
                   hydro:S.hydro,cold:S.cold,temp:S.temp,poolishCold:S.poolishCold,
                   poolishAndel:S.poolishAndel,poolishH:S.poolishH,bigaH:S.bigaH,
                   hurtigH:S.hurtigH,kveldH:S.kveldH};
      const _lang0=window._lang; window._lang='no';
      let tekst='';
      for(const m of ['standard','poolish','biga','mania','hurtig','kveld'])
      for(const t of ['napoletana','newyork','langpanne','chicago','ingenelting']){
        S.method=m; S.type=t; S.oven='pizza'; S.mode='start'; S.mel=500; S.hydro=65;
        S.cold=48; S.temp=22; S.poolishCold=false; S.poolishAndel=0.5;
        S.poolishH=14; S.bigaH=18; S.hurtigH=4; S.kveldH=10;
        let steps=null;
        try{ steps=stepsForAnchor(new Date(2027,2,3,10,0)); }catch(e){ continue; }
        for(const s of (steps||[]))
          tekst += ' ' + [s.title,s.desc,s.why,s.tip].join(' ') + ' ' + (s.substeps||[]).join(' ');
      }
      Object.assign(S,saved); window._lang=_lang0;
      const lav=tekst.toLowerCase();
      const dekkerOrd = v => ORDLISTE.some(o => o.treff.some(t => {
        const tt=t.toLowerCase().trim();
        return tt.includes(v) || v.includes(tt);
      }));
      const doede = ORDLISTE.filter(o => !o.treff.some(t => lav.includes(t.toLowerCase())))
                            .map(o => o.ord);
      const VAKT = ['gluten','autolyse','poolish','biga','ferment','hydrer','emne',
                    'overflatespenning','leopard','ovnsløft','etterheving','bulk',
                    'temperer','extensibel','ekstensibel','strekkbar'];
      const uforklart = VAKT.filter(v => lav.includes(v) && !dekkerOrd(v));
      return {
        doede, uforklart, antallOppslag: ORDLISTE.length, tegn: tekst.length,
        ovnsloftForst: !lav.includes('oven spring') || lav.includes('ovnsløft'),
        // Med ledende mellomrom: «stekedekket er varmt lenge» inneholder
        // «dekket er varmt lenge» som delstreng, saa sjekken maa se paa ordet
        // og ikke bare tegnrekka. Min egen forste versjon feilet paa nettopp det.
        dekketEntydig: !lav.includes(' dekket er varmt lenge') &&
                       !lav.includes(' dekket er kaldest'),
        iManualNo: (()=>{ const l=window._lang; window._lang='no';
                          const h=buildManualHTML(); window._lang=l;
                          return h.includes('Ordliste') && h.includes(ORDLISTE[0].f.slice(0,40)); })(),
        iManualEn: (()=>{ const l=window._lang; window._lang='en';
                          const h=buildManualHTML(); window._lang=l;
                          return h.includes('Glossary') && h.includes(ORDLISTE[0].fEn.slice(0,40)); })()
      };
    }""")
    ok157 = (r157.get('doede') == [] and r157.get('uforklart') == []
             and r157.get('antallOppslag', 0) >= 12
             and r157.get('ovnsloftForst') is True
             and r157.get('dekketEntydig') is True
             and r157.get('iManualNo') is True and r157.get('iManualEn') is True)
    results.append(('glossary_explains_the_jargon_the_steps_actually_use', ok157, r157))

    # F30 trinn 2 (v0.791): fagordene er trykkbare i stegteksten. Backloggen
    # antok at hvert ord maatte merkes i KILDEteksten, og bandt derfor jobben til
    # F29 - 45 steg og 541 mengdeuttrykk. Ordlista er data, saa merkingen kan
    # gjoeres i den ferdig rendrede teksten i stedet, og kildestrengene staar urort.
    #
    # Det flytter risikoen: den ligger ikke lenger i aa glemme et ord, men i aa
    # odelegge markup eller merke feil ord. Begge deler testes her.
    r158 = page.evaluate("""() => {
      const sv={m:S.method,pc:S.poolishCold,ph:S.poolishH,c:S.cold,mo:S.mode};
      window._planChosen=true; setLayout('mob');
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      S.method='poolish'; S.poolishCold=true; S.poolishH=18; S.cold=24; S.mode='start';
      window._openTip=new Set([0,1,2,3,4,5,6,7,8,9]);
      window._openSub=new Set([0,1,2]);
      mobShowTab('plan'); mobGen();
      const rot=document.getElementById('mob-plan-content');
      const merket=[...rot.querySelectorAll('.fagord')];
      // Markup: teksten skal vaere UENDRET av merkingen. Sammenlign innerText
      // mot samme tekst med merkingen fjernet.
      const kopi=rot.cloneNode(true);
      kopi.querySelectorAll('.fagord').forEach(e=>e.replaceWith(...e.childNodes));
      // textContent, ikke innerText: `kopi` er frakoblet fra dokumentet og har
      // dermed ingen layout, saa innerText der oppfoerer seg som textContent
      // mens rot.innerText tar med CSS. De to er ikke sammenlignbare.
      const uendret = kopi.textContent.replace(/\s+/g,' ').trim()
                    === rot.textContent.replace(/\s+/g,' ').trim();
      // Bare foerste forekomst per tekstblokk.
      const perBlokk=[...rot.querySelectorAll('.mob-sdesc')].map(d=>
        [...d.querySelectorAll('.fagord')].map(x=>x.textContent.toLowerCase()));
      const duplikat = perBlokk.some(a=>new Set(a).size!==a.length);
      // Understeg er en trykkflate for avhaking - ingen ord der.
      const iUnderseg = rot.querySelectorAll('.substep-item .fagord').length;
      // Telling alene er for svakt: skrur man av merkingen i BESKRIVELSEN
      // holder tips-blokkene totalen oppe, og mutasjonen slipper gjennom.
      // Maalt: det gjorde den. Derfor telles blokkene hver for seg - og de maa
      // telles HER, for nullstillingen nederst tegner planen paa nytt med
      // standardvalg og lukkede tips. Foerste forsok talte den planen.
      const iDesc = rot.querySelectorAll('.mob-sdesc .fagord').length;
      const iTips = rot.querySelectorAll('.mob-swhy .fagord, .mob-stip .fagord').length;
      // «rundt 20 min» er preposisjonen, ikke formingsordet. Denne falske
      // positiven fantes i forste versjon fordi treffordet var 'rund '.
      const feilOrd = merket.map(x=>x.textContent.toLowerCase())
                            .filter(o=>['rundt','rundtur','bolle','bollen'].includes(o));
      // Trykk skal aapne forklaringen.
      let popup=null;
      if(merket.length){ merket[0].click();
        const b=document.getElementById('fagord-boks');
        popup = b ? {harOrd:!!b.querySelector('.fagord-ord').textContent.trim(),
                     harTekst:b.querySelector('.fagord-tekst').textContent.length>30} : null;
        b&&b.remove(); }
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      S.method=sv.m;S.poolishCold=sv.pc;S.poolishH=sv.ph;S.cold=sv.c;S.mode=sv.mo;
      window._openTip=new Set(); window._openSub=new Set(); mobGen();
      return {antall:merket.length, iDesc, iTips, uendret, duplikat, iUnderseg, feilOrd, popup};
    }""")
    ok158 = (r158.get('antall', 0) >= 10
             and r158.get('iDesc', 0) >= 5
             and r158.get('iTips', 0) >= 3
             and r158.get('uendret') is True
             and r158.get('duplikat') is False
             and r158.get('iUnderseg') == 0
             and r158.get('feilOrd') == []
             and (r158.get('popup') or {}).get('harOrd') is True
             and (r158.get('popup') or {}).get('harTekst') is True)
    results.append(('jargon_in_the_steps_is_tappable_without_touching_the_text', ok158, r158))

    # v0.792: vinkestyringen er tatt UT av Fokus - meldt «saann halv god», og en
    # halvgod gest midt i et steg koster mer enn den gir. Den bor naa i
    # Mer -> Utproving som en 6x6 treningsrute.
    #
    # Merk hvorfor ruta finnes: i Fokus ser man bare RESULTATET (steget hoppet,
    # eller ikke). Man ser aldri om detektoren bommet eller leste feil retning,
    # og de to krever helt ulik fiks. Ruta skiller dem: den teller riktig retning
    # separat fra bom.
    #
    # Testen sjekker ogsaa at Fokus IKKE lenger tilbyr vinkebryteren. Uten den
    # sjekken ville de eldre vink-testene fortsatt vaert gronne mens funksjonen
    # var uraakelig for brukeren - de kaller vinkToggle() direkte.
    r159 = page.evaluate("""async () => {
      const ut={};
      window._planChosen=true; setLayout('mob');
      if(!(window._steps||[]).length) window._steps=stepsForAnchor(new Date(2027,2,3,10,0));
      // 1) Fokus tilbyr ikke lenger vink
      openFocus();
      const ov=document.getElementById('focus-overlay');
      ut.fokusUtenVink = !/vinkToggle\(/.test(ov.innerHTML);
      ut.fokusHarKlapp = /klappToggle\(/.test(ov.innerHTML);
      // Den lange klappetiketten vises bare NAAR klapp er paa, saa staten maa
      // settes for aa se den. Foerste forsok leste av-teksten og feilet.
      const påFør=KLAPP.på; KLAPP.på=true; renderFocus();
      const ov2=document.getElementById('focus-overlay');
      ut.klappSierTre = /3\s*rull|3\s*scroll/i.test(ov2.innerText || ov2.textContent);
      KLAPP.på=påFør; renderFocus();
      closeFocus();
      // 2) Inngangen finnes under Mer
      ut.inngangFinnes = !!document.getElementById('mob-vinktrening');
      // 3) Ruta: 6x6, ett maal, deg i midten
      VT.rad=2; VT.kol=2; VT.treff=0; VT.bom=0; VT.følge=0; VT.beste=0; VT.logg=[];
      vinktreningNyttMål();
      const d=document.createElement('div'); d.innerHTML=vinktreningHTML();
      ut.antallCeller = d.querySelectorAll('.vt-celle').length;
      ut.enDeg  = d.querySelectorAll('.vt-du').length;
      ut.etMål  = d.querySelectorAll('.vt-mal').length;
      // 4) Riktig retning telles riktig: legg maalet rett til hoyre og vink dit
      VT.rad=2; VT.kol=2; VT.mål={r:2,k:4}; VT.treff=0; VT.bom=0; VT.følge=0; VT.beste=0; VT.logg=[];
      vinktreningFlytt('høyre');
      ut.motMål = {kol:VT.kol, treff:VT.treff, bom:VT.bom, følge:VT.følge};
      vinktreningFlytt('venstre');            // bort fra maalet
      ut.fraMål = {kol:VT.kol, treff:VT.treff, bom:VT.bom, følge:VT.følge};
      // 5) Kantene holder - ingen negativ rad/kolonne
      VT.rad=0; VT.kol=0; vinktreningFlytt('opp'); vinktreningFlytt('venstre');
      ut.kantHolder = VT.rad===0 && VT.kol===0;
      // 6) Naar man naar maalet kommer et nytt, og det er ikke der man staar
      VT.rad=2; VT.kol=3; VT.mål={r:2,k:4};
      vinktreningFlytt('høyre');
      ut.nyttMål = !!VT.mål && !(VT.mål.r===VT.rad && VT.mål.k===VT.kol);
      // 7) Lukking rydder opp
      window._vinktrening=true; lukkVinktrening();
      ut.lukketRydder = !window._vinktrening && !VINK.på;
      // 8) TELLINGEN, ikke bare etiketten. Foerste versjon av denne testen
      //    sjekket at teksten sa «3 rull» - og da slapp en mutasjon som fjernet
      //    selve tredjenivaaet rett gjennom. Her drives klappTikk med en stubbet
      //    lyddetektor, saa den EKTE tellelogikken kjores.
      const ekteVurder=window.klappVurder, ekteUt=window.klappUtløst;
      const ekteAnalyse=KLAPP.analyse, ekteBuf=KLAPP.buf, ekteVent=KLAPP.ventende;
      KLAPP.analyse={getByteTimeDomainData:()=>{}}; KLAPP.buf=new Uint8Array(8);
      KLAPP.ventende=0; window.klappVurder=()=>true;
      const logg=[]; window.klappUtløst=r=>logg.push(r);
      const vent=ms=>new Promise(r=>setTimeout(r,ms));
      klappTikk();                       await vent(KLAPP_PAR+120);
      const ettKlapp=logg.slice(); logg.length=0;
      KLAPP.ventende=0;
      klappTikk(); klappTikk();          await vent(KLAPP_PAR+120);
      const toKlapp=logg.slice(); logg.length=0;
      KLAPP.ventende=0;
      klappTikk(); klappTikk(); klappTikk();
      const treKlappStraks=logg.slice(); await vent(KLAPP_PAR+120);
      const treKlappEtter=logg.slice();
      window.klappVurder=ekteVurder; window.klappUtløst=ekteUt;
      KLAPP.analyse=ekteAnalyse; KLAPP.buf=ekteBuf; KLAPP.ventende=ekteVent;
      ut.telling={ett:ettKlapp, to:toKlapp, treStraks:treKlappStraks, treEtter:treKlappEtter};
      // 9) RULLERETNINGEN er en TILSTAND, ikke en posisjonssjekk. Spor man «er
      //    jeg helt nede?» hver gang, ruller man opp ett hakk, er ikke lenger
      //    nede, og neste tre-klapp ruller ned igjen - man vipper mellom de to
      //    siste skjermene og kommer aldri opp. Testen fanger nettopp det:
      //    andre kall MAA ogsaa si «opp», selv om vi da ikke staar i bunnen.
      const gml=document.getElementById('focus-scroll');
      if(gml) gml.id='focus-scroll-lagret';
      const boks=document.createElement('div');
      boks.id='focus-scroll';
      boks.style.cssText='position:fixed;left:-9999px;top:0;width:200px;height:100px;overflow:auto';
      boks.innerHTML='<div style="height:600px"></div>';
      document.body.appendChild(boks);
      window._klappRullOpp=undefined;
      const r1=klappRull();                       // fra toppen -> ned
      boks.scrollTop=boks.scrollHeight;           // vi er i bunnen
      const r2=klappRull();                       // -> skal snu til opp
      boks.scrollTop=Math.round((boks.scrollHeight-boks.clientHeight)/2);  // midt paa
      const r3=klappRull();                       // -> skal FORTSATT si opp
      boks.scrollTop=0;                           // i toppen
      const r4=klappRull();                       // -> snur tilbake til ned
      boks.remove();
      const lagret=document.getElementById('focus-scroll-lagret');
      if(lagret) lagret.id='focus-scroll';
      ut.rull={r1,r2,r3,r4};
      // Og: er alt synlig, skal den ikke late som noe skjedde.
      const liten=document.createElement('div');
      liten.id='focus-scroll';
      liten.style.cssText='position:fixed;left:-9999px;top:0;width:200px;height:100px;overflow:auto';
      liten.innerHTML='<div style="height:10px"></div>';
      document.body.appendChild(liten);
      ut.rullIngenting = klappRull();
      liten.remove();
      return ut;
    }""")
    ok159 = (r159.get('fokusUtenVink') is True
             and r159.get('fokusHarKlapp') is True
             and r159.get('klappSierTre') is True
             and r159.get('inngangFinnes') is True
             and r159.get('antallCeller') == 36
             and r159.get('enDeg') == 1 and r159.get('etMål') == 1
             and (r159.get('motMål') or {}).get('kol') == 3
             and (r159.get('motMål') or {}).get('treff') == 1
             and (r159.get('fraMål') or {}).get('bom') == 1
             and (r159.get('fraMål') or {}).get('følge') == 0
             and r159.get('kantHolder') is True
             and r159.get('nyttMål') is True
             and r159.get('lukketRydder') is True
             # Tellingen: 1 -> neste, 2 -> forrige, 3 -> rull UMIDDELBART
             # (ingenting kommer etter tre, saa den trenger ikke vente).
             and (r159.get('telling') or {}).get('ett') == ['neste']
             and (r159.get('telling') or {}).get('to') == ['forrige']
             and (r159.get('telling') or {}).get('treStraks') == ['rull']
             and (r159.get('telling') or {}).get('treEtter') == ['rull']
             and (r159.get('rull') or {}) == {'r1':'ned','r2':'opp','r3':'opp','r4':'ned'}
             and r159.get('rullIngenting') == 'ingenting')
    results.append(('wave_moved_to_a_practice_grid_and_clapping_took_over_focus', ok159, r159))

    # v0.793: Fra-til-kortet skrev «Poolish · 54 timer», men tallet er S.cold -
    # KJOELESKAPSTIDEN, ikke poolishen. Meldt inn: «Det staar poolish tid 54
    # timer. Og bruker 69 timer 20 min.» Maalt paa det scenariet: poolish 14 t,
    # kjoeleskapsheving 49,75 t, resten 5,3 t = 69,3. Planen var riktig; det var
    # etiketten som ikke sa hva tallet var.
    #
    # Testen kobler ETIKETTEN til den EKTE planen: tallene i teksten maa vaere de
    # samme timene stegkjeden faktisk bruker. Da kan de to ikke drive fra
    # hverandre senere - som er hele grunnen til at feilen oppsto.
    r160 = page.evaluate("""() => {
      const sv={m:S.method,mo:S.mode,ph:S.poolishH,pc:S.poolishCold,bh:S.bigaH,c:S.cold,l:window._lang};
      window._lang='no';
      const ut={};
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      S.mel=500; S.hydro=65; S.temp=22; S.type='napoletana';
      // 1) Begge fasene skal staa, og forspillet skal si HVOR det staar.
      S.poolishH=14; S.poolishCold=false;
      ut.poolishRom = winValText('poolish',54);
      S.poolishCold=true; S.poolishH=18;
      ut.poolishKald = winValText('poolish',54);
      S.poolishCold=false; S.poolishH=14;
      S.bigaH=18; ut.biga = winValText('biga',54);
      ut.standard = winValText('standard',54);
      // 2) Tallene i etiketten maa vaere de EKTE timene i planen.
      S.method='poolish'; S.mode='end'; S.cold=54; S.poolishH=14; S.poolishCold=false;
      const steps=stepsForAnchor(new Date(2026,7,15,16,0));
      const t=i=>new Date(steps[i].at).getTime();
      const finn=re=>steps.findIndex(x=>re.test(x.title));
      const iPool=finn(/lag poolish/i), iMix=finn(/bland ferdig deig/i);
      const iForm=finn(/form emner/i), iStek=steps.length-1;
      ut.ekteForspillT = +(((t(iMix)-t(iPool))/36e5).toFixed(2));
      ut.ekteKaldblokkT = +(((t(iStek)-t(iForm))/36e5).toFixed(2));
      ut.ekteTotalT = +(((t(iStek)-t(0))/36e5).toFixed(2));
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      S.method=sv.m;S.mode=sv.mo;S.poolishH=sv.ph;S.poolishCold=sv.pc;S.bigaH=sv.bh;S.cold=sv.c;
      window._lang=sv.l;
      return ut;
    }""")
    _pr = r160.get('poolishRom','')
    ok160 = (
      # Forspill OG kaldheving, med sted for forspillet.
      '14' in _pr and '54' in _pr and 'romtemp' in _pr and 'kaldheving' in _pr
      and 'kjøleskap' in r160.get('poolishKald','') and '18' in r160.get('poolishKald','')
      and '18' in r160.get('biga','') and 'romtemp' in r160.get('biga','')
      # Langtidsdeig har ikke noe forspill - da skal det bare staa kaldhevingen.
      and r160.get('standard','').strip() == '54t kaldheving'
      # Etiketten maa stemme med planen: 14 t forspill, og kaldblokka er de 54
      # minus forming og benketid, som ligger inne i samme blokk.
      and abs(r160.get('ekteForspillT',0) - 14) < 0.4
      and abs(r160.get('ekteKaldblokkT',0) - 54) < 0.4
      and abs(r160.get('ekteTotalT',0) - 69.3) < 0.5)
    results.append(('window_card_says_which_hours_it_is_talking_about', ok160, r160))

    # v0.794: gjaeringstiden staar naa i selve melnedtrekket. Foer dette maatte
    # man velge mel, se planen, lese varselet og gaa tilbake for aa faa svar paa
    # «hvilket mel taaler 69 timer?» - tallet fantes, men laa ett skritt for sent.
    #
    # Testen sammenligner teksten med MELTYPER-dataene i stedet for aa fryse en
    # liste her: nye mel fra serveren skal dekkes automatisk. «Annet mel» har med
    # vilje et umulig spenn ({mn:999, mx:0}) slik at ingen varsler slaar ut paa et
    # mel appen ikke kjenner - skrevet ut ville det blitt «999-0 t», saa testen
    # holder eksplisitt oeye med at det ikke lekker ut i lista.
    r161 = page.evaluate("""() => {
      const sv={l:window._lang, mt:S.meltype};
      const les=id=>{ const el=document.getElementById(id);
        return el ? [...el.options].map(o=>({v:o.value, t:o.textContent})) : null; };
      const ut={avvik:[], riktig:true};
      window._lang='no'; populateMeltypeSelects();
      const no=les('gmel')||[];
      ut.antall=no.length; ut.melTall=MELTYPER.length;
      MELTYPER.forEach(f=>{
        const rad=no.find(o=>o.v===f.v);
        if(!rad){ ut.riktig=false; ut.avvik.push('mangler '+f.v); return; }
        if(f.generic){
          ut.generisk=rad.t;
          if(/\\d/.test(rad.t)){ ut.riktig=false; ut.avvik.push('generisk viser tall: '+rad.t); }
          return;
        }
        const vent=`${f.t} · ${f.ferm.mn}–${f.ferm.mx} t`;
        if(rad.t!==vent){ ut.riktig=false; ut.avvik.push(rad.t+' != '+vent); }
      });
      ut.eksempel=(no.find(o=>o.v==='manitoba')||{}).t;
      // v0.801: NØKLENE er frosne, navnene er det ikke. `v` ligger lagret i
      // hver bakelogg (saveBake lagrer config:{...S}), så en omdøpt nøkkel
      // foreldreloeser historikken din i stillhet. Navnet `t` er bare visning -
      // «Caputo Couco» ble rettet til «Caputo Cuoco» uten aa roere noekkelen.
      ut.nokler = melEkte().map(f=>f.v).sort().join(',');
      ut.cuoco  = (MELTYPER.find(f=>f.v==='couco')||{}).t;
      window._lang='en'; populateMeltypeSelects();
      const en=les('gmel')||[];
      ut.enEksempel=(en.find(o=>o.v==='manitoba')||{}).t;
      ut.enGenerisk=(en.find(o=>(MELTYPER.find(f=>f.v===o.v)||{}).generic)||{}).t;
      ut.enTimer=en.filter(o=>!(MELTYPER.find(f=>f.v===o.v)||{}).generic)
                   .every(o=>/ · \\d+–\\d+ h$/.test(o.t));
      // Valgt mel skal overleve at lista bygges paa nytt - hele grunnen til at
      // funksjonen leser `cur` foer den skriver om innmaten.
      window._lang='no';
      const el=document.getElementById('gmel'); el.value='couco';
      populateMeltypeSelects();
      ut.beholdtValg = el.value==='couco';
      // Mobilnedtrekkene mates fra samme funksjon og skal ha samme innhold.
      ut.mobilLik = JSON.stringify(les('mob-gmel')) === JSON.stringify(les('gmel'));
      window._lang=sv.l; S.meltype=sv.mt; populateMeltypeSelects();
      return ut;
    }""")
    ok161 = (r161.get('riktig') is True
             and r161.get('antall') == r161.get('melTall')
             and r161.get('eksempel') == 'Caputo Manitoba Oro · 24–120 t'
             and r161.get('enEksempel') == 'Caputo Manitoba Oro · 24–120 h'
             and r161.get('generisk') == 'Annet mel / ikke i listen'
             and r161.get('enGenerisk') == 'Other / not listed'
             and r161.get('enTimer') is True
             and r161.get('beholdtValg') is True
             and r161.get('mobilLik') is True
             and r161.get('nokler') == ('couco,dallari,doppio_zero,manitoba,nuvola,pizzeria,'
                                        'ramlosa_tipo00,regal_pizzamel,regal_tipo00,vanlig_hvetemel')
             and r161.get('cuoco') == 'Caputo Cuoco')
    results.append(('flour_dropdown_shows_fermentation_range', ok161, r161))

    # v0.795: appen hadde FIRE lister over metoder, og de var ikke like. Meldt
    # inn: «Metoder du blir tilbudt burde ogsaa vaere paa fra og til maaten.»
    # Maalt foer fiksen: metodefilteret og Smart-plan tilbød 6, mobilkortene 6,
    # men PC-kortene 5 og Fra-til 5 - begge manglet Mania. Du kunne altsaa skru
    # Mania av og paa i filteret som styrer Fra-til, mens den aldri kunne komme
    # opp der uansett hva du valgte.
    #
    # Testen fryser ikke et tall, den binder listene sammen: alle metoder med
    # smartPlan i METHODS-registeret skal finnes ALLE de fire stedene. En ny
    # metode som legges inn ett sted felles her i stedet for aa bli oppdaget i
    # bruk et halvt aar senere.
    #
    # Mania er den eneste metoden uten justerbar variabel (tom `key`). Da maa to
    # ting holde: planen maa faa en ekte lengde i vinduet, og aa velge den maa
    # ikke skrive noe i S - hverken en tom noekkel eller en tilfeldig time.
    r162 = page.evaluate("""() => {
      const sv={l:window._lang};
      window._lang='no';
      const ut={};
      const sett=a=>[...new Set(a)].sort().join(',');
      ut.registeret = sett(Object.keys(METHODS).filter(k=>METHODS[k].smartPlan));
      ut.filteret   = sett(BETA_METHOD_DEFS.map(d=>d[0]));
      ut.fraTil     = sett(WINDOW_METHODS.map(d=>d.m));
      ut.pcKort     = sett([...document.querySelectorAll('#gmet .mc')].map(e=>e.dataset.v));
      try{ mobMethodCards(); }catch(e){}
      ut.mobKort    = sett([...document.querySelectorAll('#mob-gmet > div')].map(e=>e.dataset.v||''));
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      S.mel=500; S.type='napoletana'; S.hydro=65; S.temp=22;
      // v0.830: ankeret laa 6 dager frem da testen ble skrevet (v0.795) — og
      // raatnet: searchAllMethods filtrerer paa «kan startes NAA», saa da
      // virkeligheten tok igjen datoen falt de lange metodene ut en etter en.
      // Langt-frem-anker (2027) er immunt; det testen binder er LISTENE, ikke
      // datoen.
      ut.smartPlan  = sett((searchAllMethods(new Date(2027,7,20,18,0))||[])
                            .map(c=>(c.snapshot||{}).method).filter(Boolean));
      // Fra-til med et romslig vindu: alle seks skal faa plass.
      const cands=windowCandidates(new Date(2027,7,20,18,0), 5*24*60);
      ut.kandidater = sett(cands.map(c=>c.method));
      const mania=cands.find(c=>c.method==='mania');
      ut.maniaPasser = !!(mania && mania.best);
      // Lengden maa vaere Manias EKTE kjede, ikke en gjetning.
      const fasit=(MANIA_T.POOLISH+MANIA_T.CHILL+MANIA_T.MIX+MANIA_T.RISE1
                   +MANIA_T.ROOM1+MANIA_T.COLDBULK+MANIA_T.FINAL);
      ut.maniaSpenn = mania && mania.best ? mania.best.span : null;
      ut.maniaFasit = fasit;
      ut.maniaTittel = winValText('mania', mania && mania.best ? mania.best.val : null);
      ut.maniaUnder  = winOptLabel('mania', mania && mania.best ? mania.best.val : null);
      // Aa velge den skal bytte metode og ROERE INGENTING ANNET.
      const foer=JSON.stringify({c:S.cold,h:S.hurtigH,k:S.kveldH,p:S.poolishH,b:S.bigaH});
      applyWindowCandidate('mania', mania?mania.key:'', mania&&mania.best?mania.best.val:null);
      ut.etterMetode = S.method;
      ut.uroert = JSON.stringify({c:S.cold,h:S.hurtigH,k:S.kveldH,p:S.poolishH,b:S.bigaH})===foer;
      ut.tomNokkel = Object.prototype.hasOwnProperty.call(S,'');
      // PC-siden: den faste strukturen har ingen kald slider aa dra i.
      mCards(); document.querySelectorAll('#gmet .mc').forEach(e=>{ if(e.dataset.v==='mania') e.onclick(); });
      ut.pcSliderSkjult = (document.getElementById('cwrap')||{}).style.display==='none';
      ut.pcValgt = S.method==='mania';
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      window._lang=sv.l;
      try{ mCards(); mobMethodCards(); }catch(e){}
      return ut;
    }""")
    _reg = r162.get('registeret')
    ok162 = (
      # Ett register, fem lister som maa vaere enige med det.
      bool(_reg) and 'mania' in (_reg or '')
      and r162.get('filteret') == _reg
      and r162.get('fraTil') == _reg
      and r162.get('pcKort') == _reg
      and r162.get('mobKort') == _reg
      and r162.get('smartPlan') == _reg
      and r162.get('kandidater') == _reg
      # Mania faar plass, og lengden er kjedens egen.
      and r162.get('maniaPasser') is True
      and r162.get('maniaSpenn') == r162.get('maniaFasit')
      # Etiketten sier hva de faste fasene ER - ikke «null timer», og ikke
      # «kaldheving», som er det den falt ned paa uten egen gren.
      and 'null' not in (r162.get('maniaTittel') or 'null')
      and '12t poolish' in (r162.get('maniaTittel') or '')
      and '10t udelt' in (r162.get('maniaTittel') or '')
      and 'kaldheving' not in (r162.get('maniaUnder') or 'kaldheving')
      and 'Pizzamania' in (r162.get('maniaUnder') or '')
      # Metoden uten skruer skal ikke skrive i S.
      and r162.get('etterMetode') == 'mania'
      and r162.get('uroert') is True
      and r162.get('tomNokkel') is False
      and r162.get('pcValgt') is True
      and r162.get('pcSliderSkjult') is True)
    results.append(('every_offered_method_is_offered_everywhere', ok162, r162))

    # v0.796: melkurven. Meldt inn: «man kan krysse av for meltyper man har saa
    # justerer oppskriften og tilbudte pizza etter det.» Valgt form: MERKE, ikke
    # skjule - skjuler vi Manitoba fordi du ikke har den, faar du aldri vite at
    # deigen du proever aa lage finnes.
    #
    # Testen vokter nettopp det loeftet, i tillegg til at kurven virker: ingen
    # mel skal forsvinne fra nedtrekket uansett hva du haker av. Og den sjekker
    # blindveien: haker du av ALT, skal appen falle tilbake til noeytralt i
    # stedet for aa staa uten svar.
    r163 = page.evaluate("""() => {
      const sv={l:window._lang, mt:S.meltype, ty:S.type, hy:S.hydro,
                lagret:(()=>{try{return localStorage.getItem('pizzaMelkurv');}catch(e){return null;}})()};
      window._lang='no';
      const ut={};
      const alle=()=>melEkte().map(f=>f.v);
      const sett=(v,på)=>{ if(harMel(v)!==på) toggleMelkurv(v); };
      const lista=()=>{ const el=document.getElementById('gmel');
        return {grupper:[...el.querySelectorAll('optgroup')].map(g=>g.label),
                verdier:[...el.querySelectorAll('option')].map(o=>o.value)}; };
      // 1) Standard: alt paa -> ingen grupper, lista som foer.
      alle().forEach(v=>sett(v,true));
      ut.startAlle = !melkurvErDelmengde();
      ut.startListe = lista();
      // 2) Delmengde: to grupper, men ALLE melene staar fortsatt der.
      alle().forEach(v=>sett(v, v==='dallari'||v==='doppio_zero'));
      const l2=lista();
      ut.grupper = l2.grupper;
      ut.ingenBorte = l2.verdier.length===ut.startListe.verdier.length
                   && ut.startListe.verdier.every(v=>l2.verdier.includes(v));
      ut.spenn = melkurvSpenn();
      renderMelkurv();
      ut.etikett = document.getElementById('melkurv-lbl').textContent;
      ut.oppsummering = document.getElementById('melkurv-sum').textContent;
      ut.rader = document.querySelectorAll('#melkurv-rows > div').length;
      // 3) Rangeringen i Smart-plan teller melkurven, ikke alle mel i verden.
      ut.stotte48Kurv = flourMatchesForHours(48).length;
      ut.stotte12Kurv = flourMatchesForHours(12).length;
      // 4) Forslaget leter i kurven foerst, og merker naar det maa utenfor.
      S.hydro=65; S.type='napoletana';
      ut.beste12 = (findBestMatchingFlour(12,65)||{}).v;
      ut.beste12Mitt = harMel(ut.beste12);
      ut.beste48 = (findBestMatchingFlour(48,65)||{}).v;
      ut.beste48Mitt = harMel(ut.beste48);
      // Skillende tilfelle: med bare Couco i kurven passer BAADE Doppio Zero
      // (som staar foerst i MELTYPER) og Couco paa 20 t / 65 %. Uten kurv-
      // preferansen vinner Doppio Zero - et mel du nettopp sa at du ikke har.
      alle().forEach(v=>sett(v, v==='couco'));
      ut.besteSkille = (findBestMatchingFlour(20,65)||{}).v;
      alle().forEach(v=>sett(v, v==='dallari'||v==='doppio_zero'));
      S.method='standard'; S.mode='start'; S.cold=48; S.meltype='dallari';
      const varsel=meltypeWarningHTML();
      ut.varselMerker = /ikke i kurven din/.test(varsel);
      // 5) Typenotatet: bare naar kurven ikke rekker typens anbefalte hydrering.
      sett('doppio_zero', false);            // igjen: bare Dallari, 55-60%
      S.type='napoletana'; renderMelkurvTypeNote();
      ut.typeNotat = document.getElementById('gtype-melnote').textContent;
      sett('doppio_zero', true);             // 60-70% dekker 65%
      renderMelkurvTypeNote();
      ut.typeNotatVekk = document.getElementById('gtype-melnote').textContent;
      // 6) Blindveien: haker du av alt, skal appen bli noeytral - ikke svarloes.
      alle().forEach(v=>sett(v,false));
      ut.tomtSpenn = melkurvSpenn();
      ut.tomtIngenGrupper = lista().grupper.length===0;
      ut.tomtStotte = flourMatchesForHours(48).length;
      renderMelkurv();
      ut.tomtSum = document.getElementById('melkurv-sum').textContent;
      // 7) Valget overlever - det ligger i localStorage, ikke i S.
      sett('couco', true);
      let lagret=null; try{ lagret=JSON.parse(localStorage.getItem('pizzaMelkurv')||'{}'); }catch(e){}
      ut.lagretCouco = lagret ? lagret.couco : null;
      ut.iDeigen = Object.prototype.hasOwnProperty.call(S,'melkurv');
      // rydd
      try{ sv.lagret===null ? localStorage.removeItem('pizzaMelkurv')
                            : localStorage.setItem('pizzaMelkurv', sv.lagret); }catch(e){}
      _melkurv=null;
      S.meltype=sv.mt; S.type=sv.ty; S.hydro=sv.hy;
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      window._lang=sv.l;
      try{ populateMeltypeSelects(); renderMelkurv(); renderMelkurvTypeNote(); }catch(e){}
      return ut;
    }""")
    ok163 = (
      # Standard endrer ingenting: ingen grupper, alle mel.
      r163.get('startAlle') is True
      and (r163.get('startListe') or {}).get('grupper') == []
      # Delt i to - og loeftet: ingen mel forsvinner.
      and r163.get('grupper') == ['Melet mitt', 'Andre mel']
      and r163.get('ingenBorte') is True
      and r163.get('rader') == len((r163.get('startListe') or {}).get('verdier', [])) - 1
      and (r163.get('spenn') or {}) == {'tMn': 4, 'tMx': 24, 'hMn': 55, 'hMx': 70}
      and '2 av 10' in (r163.get('etikett') or '')
      and '4–24 timer' in (r163.get('oppsummering') or '')
      # Rangeringen teller kurven: 48t dekkes av ingen av de to, 12t av ett.
      and r163.get('stotte48Kurv') == 0
      and r163.get('stotte12Kurv') == 1
      # Forslaget velger fra kurven naar det kan, og merker naar det ikke kan.
      and r163.get('beste12Mitt') is True
      and r163.get('beste48Mitt') is False
      and r163.get('besteSkille') == 'couco'
      and r163.get('varselMerker') is True
      # Typenotatet kommer og gaar med kurvens rekkevidde.
      and 'Napoletansk' in (r163.get('typeNotat') or '')
      and '55–60%' in (r163.get('typeNotat') or '')
      and (r163.get('typeNotatVekk') or '') == ''
      # Tom kurv = «jeg har ikke sagt noe», ikke en blindvei.
      and (r163.get('tomtSpenn') or {}).get('tMx') == 120
      and r163.get('tomtIngenGrupper') is True
      and r163.get('tomtStotte') == 5
      and 'alle melene' in (r163.get('tomtSum') or '')
      # Kurven hoerer til kjoekkenet, ikke deigen.
      and r163.get('lagretCouco') is True
      and r163.get('iDeigen') is False)
    results.append(('flour_you_have_marks_the_list_without_hiding_anything', ok163, r163))

    # v0.797: melkurven og metodefilteret er to bokser av samme slag - «hva eier
    # jeg» og «hva vil jeg bli tilbudt» - og laa hver for seg, den ene inne i
    # Finjuster og den andre inne i Smart-plan. Meldt inn: «Burde ikke dette
    # ligge under mer fanen. Og metoder du vil faa tilbydd infra og til maa ogsaa
    # ligge der.» Begge bor naa i samme boks, naadd fra Mer (mobil) og ☰ Meny
    # (PC), pluss to lenker der de virker.
    #
    # Faren ved aa gi en innstilling flere innganger er aa lage flere KOPIER av
    # bryteren - to dommere som kan si ulike ting. Testen holder oeye med
    # nettopp det: kontrollene skal finnes i noeyaktig én kopi, og hver etikett
    # som nevner dem skal si det samme tallet.
    r164 = page.evaluate("""() => {
      const sv={l:window._lang,
                mk:(()=>{try{return localStorage.getItem('pizzaMelkurv');}catch(e){return null;}})(),
                bm:(()=>{try{return localStorage.getItem('pizzaBetaMethods');}catch(e){return null;}})()};
      window._lang='no'; try{ syncI18nUI(); }catch(e){}
      const g=id=>document.getElementById(id);
      const ut={};
      // Én kopi av hver kontroll - ikke én per inngang.
      ut.melLister    = document.querySelectorAll('#melkurv-rows').length;
      ut.metodeLister = document.querySelectorAll('#mob-beta-methods-rows').length;
      ut.avkryssingerUtenfor = document.querySelectorAll(
        '#melkurv-lenke [role=checkbox], #mob-beta-methods-lenke [role=checkbox]').length;
      // De gamle hjemmene skal vaere borte, ikke ligge igjen som doedt innhold.
      ut.gammelMelBoks    = !!g('melkurv-body');
      ut.gammelMetodeBoks = !!g('mob-beta-methods-body');
      // Boksen aapnes og lukkes, og fylles naar den aapnes.
      ut.foer = g('tilbud-modal').style.display||'';
      openTilbudModal();
      ut.aapen = g('tilbud-modal').style.display;
      ut.melRader    = document.querySelectorAll('#melkurv-rows > div').length;
      ut.metodeRader = document.querySelectorAll('#mob-beta-methods-rows > div').length;
      ut.melEkte     = melEkte().length;
      ut.metodeEkte  = BETA_METHOD_DEFS.length;
      // Alle inngangene peker til samme boks.
      const peker=id=>{ const e=g(id); return !!e && /openTilbudModal/.test(e.getAttribute('onclick')||''); };
      // Mer-fanen: raden ER klikkflaten, teksten ligger inni den.
      ut.inngangMerRad   = ['mer-tilbud-mel','mer-tilbud-metoder'].every(id=>{
        const e=g(id); const rad=e&&e.closest('[onclick]');
        return !!rad && /openTilbudModal/.test(rad.getAttribute('onclick')||'')
            && !!rad.closest('#mob-tips');
      });
      ut.inngangPc       = peker('pc-menu-tilbud');
      ut.inngangMelLenke = peker('melkurv-lenke');
      // v0.808 (skisse B): melRADEN i Smart-plan er den fjerde doera til samme
      // boks, og verdispennet dens maa baere SAMME tall som boksens etikett —
      // det er ikke en fjerde tekstkopi, det er samme utregning vist to steder.
      ut.inngangMelChip  = peker('beta-grunnlag-mel');
      // v0.799: metodefilteret har ingen lenke i Smart-plan lenger - det gjelder
      // Fra-til like mye, og bor derfor bare under Mer.
      ut.ingenMetLenke = !g('mob-beta-methods-lenke');
      // Etikettene skal si det samme, foer og etter en endring.
      const les=()=>({mel:[g('melkurv-lbl'),g('melkurv-lenke-lbl'),g('mer-tilbud-mel')].map(e=>e&&e.textContent),
                      met:[g('mob-beta-methods-lbl'),g('mer-tilbud-metoder')].map(e=>e&&e.textContent)});
      const enige=o=>o.mel.every(t=>t===o.mel[0]) && o.met.every(t=>t===o.met[0]);
      melEkte().forEach(f=>{ if(f.v!=='dallari' && harMel(f.v)) toggleMelkurv(f.v); });
      toggleBetaMethod('mania');
      const etter=les();
      ut.enigeEtter = enige(etter);
      ut.melVerdi = (g('beta-grunnlag-mel-verdi')||{}).textContent||'';
      ut.melTekst = etter.mel[0];
      ut.metTekst = etter.met[0];
      closeTilbudModal();
      ut.lukket = g('tilbud-modal').style.display;
      // rydd
      melEkte().forEach(f=>{ if(!harMel(f.v)) toggleMelkurv(f.v); });
      toggleBetaMethod('mania');
      try{ sv.mk===null ? localStorage.removeItem('pizzaMelkurv') : localStorage.setItem('pizzaMelkurv',sv.mk);
           sv.bm===null ? localStorage.removeItem('pizzaBetaMethods') : localStorage.setItem('pizzaBetaMethods',sv.bm); }catch(e){}
      _melkurv=null; _betaMethods=null;
      window._lang=sv.l; try{ syncI18nUI(); renderMelkurv(); renderBetaMethodFilter(); }catch(e){}
      return ut;
    }""")
    ok164 = (
      # Én kopi av hver kontroll - lenkene er veier inn, ikke egne brytere.
      r164.get('melLister') == 1 and r164.get('metodeLister') == 1
      and r164.get('avkryssingerUtenfor') == 0
      and r164.get('gammelMelBoks') is False and r164.get('gammelMetodeBoks') is False
      # Boksen aapner, fylles og lukker.
      and r164.get('foer') in ('', 'none')
      and r164.get('aapen') == 'flex' and r164.get('lukket') == 'none'
      and r164.get('melRader') == r164.get('melEkte')
      and r164.get('metodeRader') == r164.get('metodeEkte')
      # Fire innganger, samme boks.
      and r164.get('inngangMerRad') is True
      and r164.get('inngangPc') is True
      and r164.get('inngangMelLenke') is True
      and r164.get('inngangMelChip') is True
      and '1 av 10' in (r164.get('melVerdi') or '')
      and r164.get('ingenMetLenke') is True
      # Og alle etikettene sier det samme tallet.
      and r164.get('enigeEtter') is True
      and '1 av 10' in (r164.get('melTekst') or '')
      and '5 av 6' in (r164.get('metTekst') or ''))
    results.append(('what_you_are_offered_lives_in_one_box_with_several_doors', ok164, r164))

    # v0.798: meldt inn fra Fra-til - «jeg faar opp forslag paa mel som ikke har
    # lang nok fermenteringstid. Jeg har valgt flere meltyper som takler tiden.
    # burde ikke appen bytte mel til en av mine meltyper?»
    #
    # Maalt foer fiksen (kurv: Couco + Manitoba, valgt: Doppio Zero, 72t vindu):
    # alle de tre lengste kortene sa «43-45t over Caputo Doppio Zero», mens
    # Manitoba i kurven dekket samtlige. Og «Bytt til ...»-knappen kunne ikke
    # engang dukke opp: findBestMatchingFlour krevde treff paa BAADE tid og
    # hydrering, og Manitoba vil ha 70-100 % vann mot planens 65 - saa den
    # returnerte null. Appen var taus fordi den var kresen.
    #
    # Melkurven er brukerens egen opplysning om hva som staar i skapet, ikke en
    # gjetning appen gjoer paa hans vegne. Derfor byttes melet naa uten aa spoerre
    # - men kortet sier hvilket mel planen faar FOER du trykker. Stille betyr
    # uten aa spoerre, ikke uten aa si fra.
    r165 = page.evaluate("""() => {
      const sv={l:window._lang, mt:S.meltype,
                mk:(()=>{try{return localStorage.getItem('pizzaMelkurv');}catch(e){return null;}})()};
      window._lang='no';
      const ut={};
      const kurv=liste=>melEkte().forEach(f=>{ const vil=liste.includes(f.v);
                                               if(harMel(f.v)!==vil) toggleMelkurv(f.v); });
      const nullstill=()=>{ Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
                            S.mel=500; S.hydro=65; S.type='napoletana'; S.temp=22; };
      kurv(['couco','manitoba']);
      nullstill(); S.meltype='doppio_zero';
      // 1) Kortet sier hvilket mel planen faar - foer du trykker.
      S.mode='end'; window._uiMode='window';
      const dEl=document.getElementById('mob-ed'), tEl=document.getElementById('mob-et');
      const stek=new Date(Date.now()+96*3600000); stek.setHours(18,0,0,0);
      if(dEl) dEl.value=fd(stek);
      if(tEl) tEl.value='18:00';
      const start=new Date(stek.getTime()-72*3600000);
      S.winStart=fd(start)+'T'+String(start.getHours()).padStart(2,'0')+':00';
      // renderWindowPicker leser vindusstarten fra FELTENE (readWinStart) og
      // overstyrer S. Uten dette arvet testen en gammel dato fra en tidligere
      // test, vinduet ble ~140 t, og da dekker ingen mel planen - heller ikke
      // Manitoba paa 120. Koden gjorde altsaa rett; oppsettet var umulig.
      syncWinFields();
      try{ renderWindowPicker(); }catch(e){ ut.renderFeil=''+e; }
      ut.vindu=S.winStart;
      const h=(document.getElementById('mob-winres')||{}).innerHTML||'';
      ut.kortSierBruker = /Bruker Caputo Manitoba Oro/.test(h);
      ut.kortSierVann   = /vil ha 70–100% vann/.test(h);
      ut.kortKjefterIkke = !/over det Caputo Doppio Zero er ment for/.test(h);
      // 2) Byttet skjer naar planen tas i bruk, og alle tre nedtrekkene foelger.
      nullstill(); S.meltype='doppio_zero'; S.mode='end';
      applyWindowCandidate('poolish','cold',54);
      ut.etterBruk = S.meltype;
      ut.nedtrekk  = ['gmel','mob-gmel','mob-gmel-fj']
                      .map(id=>(document.getElementById(id)||{}).value);
      // 3) Helst et mel som klarer BAADE tid og vann. Mania 36t: Couco (16-54 t,
      //    60-80 %) klarer begge, Manitoba bare tiden.
      nullstill(); S.meltype='doppio_zero'; S.method='mania'; _q10Memo={k:null,v:null};
      ut.maniaTimer = +totalFermentHours().toFixed(1);
      ut.maniaBytte = (melkurvBytteFor(ut.maniaTimer, 65)||{}).v;
      // Skillende tilfelle: kurv med Pizzeria (12-48 t, 60-80 %) og Manitoba
      // (24-120 t, 70-100 %), plan 36 t paa 85 % vann. Pizzeria staar foerst og
      // klarer TIDEN - saa uten vann-preferansen vinner den, og du hadde faatt
      // et mel som ikke taaler vannet. Manitoba klarer begge.
      kurv(['pizzeria','manitoba']);
      ut.beggeKravBytte = (melkurvBytteFor(36, 85)||{}).v;
      kurv(['couco','manitoba']);
      // 4) Vaktene. Hver av dem er en grunn til IKKE aa bytte.
      nullstill(); S.meltype='couco'; S.method='kveld'; S.kveldH=24; _q10Memo={k:null,v:null};
      ut.egetMelKlarerDet = (melkurvBytteFor(totalFermentHours(), 65)||{}).v || null;
      nullstill(); S.meltype='annet';
      ut.annetMelUroert   = (melkurvBytteFor(69, 65)||{}).v || null;
      nullstill(); S.meltype='doppio_zero';
      kurv(melEkte().map(f=>f.v));          // ingen kurv erklaert = alt paa
      ut.utenKurv         = (melkurvBytteFor(69, 65)||{}).v || null;
      // 5) findBestMatchingFlour tier ikke lenger naar bare tiden kan treffes.
      ut.besteTidBare = (findBestMatchingFlour(69, 65)||{}).v;
      // 6) Smart-plan har samme oeyeblikk og maa gjoere det samme.
      kurv(['couco','manitoba']);
      nullstill(); S.meltype='doppio_zero';
      const boks=document.createElement('div'); boks.id='__t798'; document.body.appendChild(boks);
      let a=new Date(2027,7,1,18,0); while(a.getDay()!==5) a.setDate(a.getDate()+1);
      try{ renderResultBlock('__t798','fre 18:00', a.toISOString()); }catch(e){ ut.spFeil=''+e; }
      const sh=boks.innerHTML; boks.remove();
      const m=sh.match(/applyBetaResult\\((\\d+),(\\d+)\\)/);
      if(m){ try{ applyBetaResult(+m[1], +m[2]); }catch(e){ ut.spFeil2=''+e; } }
      ut.smartPlanMel = S.meltype;
      ut.smartPlanTimer = (()=>{ _q10Memo={k:null,v:null}; return +totalFermentHours().toFixed(1); })();
      // rydd
      try{ sv.mk===null ? localStorage.removeItem('pizzaMelkurv')
                        : localStorage.setItem('pizzaMelkurv', sv.mk); }catch(e){}
      _melkurv=null;
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]); S.meltype=sv.mt;
      window._uiMode=null; window._lang=sv.l;
      try{ populateMeltypeSelects(); renderMelkurv(); }catch(e){}
      return ut;
    }""")
    ok165 = (
      # Kortet forteller hva planen faar - ikke hva den ikke faar.
      r165.get('kortSierBruker') is True
      and r165.get('kortSierVann') is True
      and r165.get('kortKjefterIkke') is True
      # Byttet skjer ved bruk, og alle tre nedtrekkene foelger med.
      and r165.get('etterBruk') == 'manitoba'
      and r165.get('nedtrekk') == ['manitoba', 'manitoba', 'manitoba']
      # Helst et mel som klarer baade tid og vann.
      and r165.get('maniaBytte') == 'couco'
      and r165.get('beggeKravBytte') == 'manitoba'
      # Vaktene: eget mel som klarer det, «annet mel», og ingen erklaert kurv.
      and r165.get('egetMelKlarerDet') is None
      and r165.get('annetMelUroert') is None
      and r165.get('utenKurv') is None
      # Ikke lenger taus naar bare tiden kan treffes.
      and r165.get('besteTidBare') == 'manitoba'
      # Smart-plan gjoer det samme - melet skal ikke avhenge av hvilken fane
      # du gikk gjennom.
      and r165.get('smartPlanMel') in ('couco', 'manitoba')
      and r165.get('spFeil') is None and r165.get('spFeil2') is None)
    results.append(('a_plan_you_pick_uses_flour_you_actually_have', ok165, r165))

    # v0.799: tre ting fra samme melding. «Naar er du ledig» laa inne i
    # Smart-plan, men styrer ogsaa «du er ikke ledig da»-varslene i hele appen -
    # flyttet ut. Metodefilteret er ute av Smart-plan helt. Og: «Soerg for at det
    # ikke ligger egen logikk paa smartplan sin metoder du blir tilbudt.»
    #
    # Det gjorde det. Maalt: skrudde du av ALLE metodene, slakket Smart-plan
    # filteret og viste alle likevel («aldri en tom skjerm») - mens Fra-til bare
    # hoppet over dem. Samme innstilling ga altsaa full liste i den ene fanen og
    # tom skjerm i den andre. Slakkingen er riktig oppfoersel; den bor naa ett
    # sted og deles. Den delen av testen er den viktigste her.
    r166 = page.evaluate("""() => {
      const sv={l:window._lang,
                bm:(()=>{try{return localStorage.getItem('pizzaBetaMethods');}catch(e){return null;}})(),
                tips:(()=>{try{return localStorage.getItem('pizzaTilbudSett');}catch(e){return null;}})()};
      window._lang='no'; try{ syncI18nUI(); }catch(e){}
      const g=id=>document.getElementById(id);
      const ut={};
      // 1) Pizzatid ut av Smart-plan, inn i egen boks med to innganger.
      ut.pizzatidIBeta  = !!document.querySelector('#mob-beta #mob-pizzatid-days');
      ut.pizzatidIModal = !!document.querySelector('#pizzatid-modal #mob-pizzatid-days');
      ut.pizzatidLister = document.querySelectorAll('#mob-pizzatid-days').length;
      ut.pizzatidFoer   = g('pizzatid-modal').style.display||'';
      openPizzatidModal();
      ut.pizzatidAapen  = g('pizzatid-modal').style.display;
      ut.pizzatidDager  = document.querySelectorAll('#mob-pizzatid-days > div').length;
      closePizzatidModal();
      // Varselknappen skal lande PAA redigeringen, ikke bare i naerheten.
      openPizzatidFromWarning();
      ut.varselAapner = g('pizzatid-modal').style.display;
      closePizzatidModal();
      ut.pizzatidMer = !!g('mer-tilbud-pizzatid'); ut.pizzatidPc = !!g('pc-menu-pizzatid');
      // v0.808 (skisse B): tidsRADEN i Smart-plan-hodet er tredje doer til samme
      // boks — og verdien dens maa vaere aerlig i alle tre tilstander:
      // standardoppsett sier «standard», egne tider oppsummeres med dagene
      // slaatt sammen, og PAUSEN vinner over alt (en rad som ramser opp tider
      // mens ledig tid er av, lyver om hva soeket bruker).
      const chip=g('beta-grunnlag-tid');
      ut.pizzatidChip = !!chip && /openPizzatidModal/.test(chip.getAttribute('onclick')||'')
                     && !!chip.closest('#mob-beta');
const svSched=window._pizzatidSchedule;
      const svOff=(()=>{try{return localStorage.getItem('pizzatidOffUntil');}catch(e){return null;}})();
      try{ localStorage.removeItem('pizzatidOffUntil'); }catch(e){}
      window._pizzatidSchedule=defaultPizzatidSchedule();
      ut.sumStandard=pizzatidSammendrag();
      // v0.809 (variant 1): dagsdeler, ikke klokkeslett. Enkel uke -> to
      // grupper med helg-navn; morgen+kveld alle hverdager -> «morgen og
      // kveld»; passer ikke uken i to grupper -> aerlig fallback med antall.
      const hv=[['16:00','22:00']], he=[['10:00','22:00']];
      window._pizzatidSchedule={mon:hv,tue:hv,wed:hv,thu:hv,fri:hv,sat:he,sun:he};
      ut.sumEgne=pizzatidSammendrag();
      const mk=[['06:30','08:00'],['16:00','22:00']];
      window._pizzatidSchedule={mon:mk,tue:mk,wed:mk,thu:mk,fri:mk,sat:he,sun:he};
      ut.sumMorgenKveld=pizzatidSammendrag();
      window._pizzatidSchedule={mon:mk,tue:hv,wed:hv,thu:hv,fri:hv,sat:he,sun:he};
      ut.sumFallback=pizzatidSammendrag();
      // dagtid-delen (10-16) maa ogsaa finnes - grensen mot kveld ligger paa 16
      const dg=[['12:00','15:00']];
      window._pizzatidSchedule={mon:hv,tue:hv,wed:hv,thu:hv,fri:hv,sat:dg,sun:dg};
      ut.sumDagtid=pizzatidSammendrag();
      try{ localStorage.setItem('pizzatidOffUntil', String(Date.now()+3600000)); }catch(e){}
      ut.sumPause=pizzatidSammendrag();
      try{ svOff===null ? localStorage.removeItem('pizzatidOffUntil')
                        : localStorage.setItem('pizzatidOffUntil', svOff); }catch(e){}
      window._pizzatidSchedule=svSched;
      try{ renderGrunnlag(); }catch(e){}
      ut.subTekst = (g('mob-beta-sub')||{}).textContent||'';
      // v0.807: inngangskortet hadde samme utdaterte paastand («si naar du har
      // tid») og skal si NOEYAKTIG det samme som skjermens foerste setning —
      // to formuleringer av samme loefte driver fra hverandre, det har vi maalt.
      ut.kortTekst = (g('wiz-entry-a-sub')||{}).textContent||'';
      ut.kortLikSkjerm = ut.subTekst.startsWith(ut.kortTekst.replace(/\.$/,''));
      ut.kortUtenGammel = !/har tid/.test(ut.kortTekst);
      // 2) Metodefilteret helt ute av Smart-plan, og fortsatt i én kopi.
      ut.metodeIBeta   = !!document.querySelector('#mob-beta #mob-beta-methods-rows')
                      || !!document.querySelector('#mob-beta #mob-beta-methods-lenke');
      ut.metodeLister  = document.querySelectorAll('#mob-beta-methods-rows').length;
      // 3) ÉN regel for filteret. Dette er selve funnet.
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]); S.mel=500; S.type='napoletana';
      const bake=new Date(2027,7,20,18,0);
      const settFilter=f=>BETA_METHOD_DEFS.forEach(([k])=>{ if(betaMethodAllowed(k)!==f(k)) toggleBetaMethod(k); });
      const fraTil=()=>windowCandidates(bake, 96*60).map(c=>c.method).sort().join(',');
      const smart =()=>[...new Set(searchAllMethods(bake).map(c=>c.snapshot.method))].sort().join(',');
      settFilter(()=>true);
      ut.alleFraTil=fraTil(); ut.alleSmart=smart();
      settFilter(k=>k==='poolish');
      ut.enFraTil=fraTil(); ut.enSmart=smart();
      settFilter(()=>false);          // alt av: BEGGE skal slakke, ikke bare én
      ut.avFraTil=fraTil(); ut.avSmart=smart(); ut.slakketFlagg=window._betaFilterRelaxed;
      // Flagget settes NAAR filteret brukes, ikke naar det endres - saa det maa
      // leses etter et nytt oppslag, ellers henger forrige svar igjen.
      settFilter(()=>true); fraTil();
      ut.flaggTilbake=window._betaFilterRelaxed;
      // 4) Foerstegangstipset: staar der du er, peker til Mer, og forsvinner
      //    naar du har vaert der - ikke foer.
      try{ localStorage.removeItem('pizzaTilbudSett'); }catch(e){}
      renderTilbudTips();
      const t=(g('tilbud-tips')||{}).textContent||'';
      ut.tipsVises = t.length>0;
      ut.tipsPekerTilMer = /Mer/.test(t) && /mel du har/.test(t) && /metoder/.test(t);
      ut.tipsPaaPc = ((g('pc-tilbud-tips')||{}).textContent||'').length>0;
      openTilbudModal(); closeTilbudModal();
      ut.tipsBorteEtter = ((g('tilbud-tips')||{}).textContent||'').length===0;
      renderTilbudTips();
      ut.tipsBlirBorte  = ((g('tilbud-tips')||{}).textContent||'').length===0;
      // rydd
      try{ sv.bm===null ? localStorage.removeItem('pizzaBetaMethods')
                        : localStorage.setItem('pizzaBetaMethods', sv.bm);
           sv.tips===null ? localStorage.removeItem('pizzaTilbudSett')
                          : localStorage.setItem('pizzaTilbudSett', sv.tips); }catch(e){}
      _betaMethods=null;
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      window._lang=sv.l;
      try{ renderBetaMethodFilter(); renderTilbudTips(); syncI18nUI(); }catch(e){}
      return ut;
    }""")
    ok166 = (
      # Pizzatid ute av Smart-plan, i én kopi, med begge inngangene.
      r166.get('pizzatidIBeta') is False
      and r166.get('pizzatidIModal') is True
      and r166.get('pizzatidLister') == 1
      and r166.get('pizzatidFoer') in ('', 'none')
      and r166.get('pizzatidAapen') == 'flex'
      and r166.get('pizzatidDager', 0) >= 7
      and r166.get('varselAapner') == 'flex'
      and r166.get('pizzatidMer') is True and r166.get('pizzatidPc') is True
      and r166.get('pizzatidChip') is True
      and r166.get('sumStandard') == 'standardoppsettet'
      and r166.get('sumEgne') == 'man–fre kveld · helg hele dagen'
      and r166.get('sumMorgenKveld') == 'man–fre morgen og kveld · helg hele dagen'
      and r166.get('sumFallback') == 'egne tider · 7 dager'
      and r166.get('sumDagtid') == 'man–fre kveld · helg dag'
      and 'pause' in (r166.get('sumPause') or '')
      and 'Stemmer melet og tidene dine, stemmer planen' in (r166.get('subTekst') or '')
      and r166.get('kortLikSkjerm') is True
      and r166.get('kortUtenGammel') is True
      # Metodefilteret helt ute av Smart-plan, fortsatt én kopi.
      and r166.get('metodeIBeta') is False
      and r166.get('metodeLister') == 1
      # ÉN regel: samme filter gir samme metodesett i begge fanene ...
      and r166.get('alleFraTil') == r166.get('alleSmart')
      and r166.get('enFraTil') == 'poolish' and r166.get('enSmart') == 'poolish'
      # ... og med ALT avskrudd slakker BEGGE, ikke bare Smart-plan.
      and r166.get('avFraTil') == r166.get('alleFraTil')
      and r166.get('avSmart') == r166.get('alleSmart')
      and r166.get('slakketFlagg') is True
      and r166.get('flaggTilbake') is False
      # Førstegangstipset.
      and r166.get('tipsVises') is True
      and r166.get('tipsPekerTilMer') is True
      and r166.get('tipsPaaPc') is True
      and r166.get('tipsBorteEtter') is True
      and r166.get('tipsBlirBorte') is True)
    results.append(('settings_that_affect_everything_live_under_more', ok166, r166))

    # v0.800: meldt inn fra en ekte plan - «Se steg 2. Og temperatur paa vann.»
    # Steget sa: «Tilsett 75g kjoelig eller romtemperert vann (anbefalt ca. 4°C)».
    #
    # To maalte feil:
    #  1) Ordene var hardkodet per kjoekkenmaskin mens tallet ble regnet ut, saa
    #     de drev fra hverandre. 4°C er hverken kjoelig eller romtemperert - og
    #     foelger du ORDENE (18-22°C) i stedet for tallet, lander deigen paa
    #     25,4-26,0°C, som appens EGET varsel kaller for varm. Prosaen ledet til
    #     en deig appen selv ville protestert paa.
    #  2) De 4 gradene var gulvet i klemmingen, ikke et svar. Regnestykket ba om
    #     0,4°C. Verste maalte tilfelle: poolish 50 % + eltekrok + 26°C kjoekken
    #     ber om -53,2°C, og appen skrev «anbefalt ca. 4°C».
    #
    # Vakten mot stoey er like viktig som varselet: av 27 kombinasjoner klemmes
    # svaret i 9, men i 5 av dem koster det ingenting. Planen som ble meldt inn
    # er en av dem - 4°C gir 23,5°C deig, midt i baandet. Der skal appen tie.
    r167 = page.evaluate("""() => {
      const sv={l:window._lang};
      window._lang='no';
      const ut={};
      const sett=(met,km,rom,andel)=>{
        Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
        S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=rom; S.method=met;
        S.poolishH=14; S.bigaH=18; S.poolishCold=false; S.cold=32;
        S.kjokkenmaskin=km; S.oven='pizza'; S.mode='start';
        if(andel) S.poolishAndel=andel;
        _q10Memo={k:null,v:null};
      };
      // 1) Ordene foelger tallet. Tre punkter langs skalaen.
      sett('poolish','ankarsrum',22);            // 4°C
      ut.kaldFrase=waterTempPhrase(); ut.kaldTall=calcWaterTempC(23);
      sett('standard','ankarsrum',22);           // 17°C
      ut.kjoligFrase=waterTempPhrase(); ut.kjoligTall=calcWaterTempC(23);
      sett('biga','ankarsrum',22);               // 14°C
      ut.bigaFrase=waterTempPhrase(); ut.bigaTall=calcWaterTempC(23);
      // Ingen frase skal si «romtemperert» om vann under 15 grader.
      ut.ingenLoegn=[ut.kaldFrase,ut.kjoligFrase,ut.bigaFrase]
        .every(f=>!/romtemperert/.test(f));
      // Ordet skal ogsaa BYTTE naar tallet gjoer det.
      ut.uliktOrd = ut.kaldFrase.split(' (')[0] !== ut.kjoligFrase.split(' (')[0];
      // 2) Klemt OG dyrt -> si fra. Klemt og gratis -> ti stille.
      sett('poolish','ankarsrum',22);
      ut.gratisKlemt = { klemt:Math.abs(calcWaterTempRaw(23)-calcWaterTempC(23))>0.6,
                         varsel:!!vannIkkeNok(23), frase:waterTempPhrase() };
      sett('poolish','annen',26);                // raa -53,2°C, deig 31°C
      const dyr=vannIkkeNok(23);
      ut.dyrKlemt = { raa:dyr&&dyr.raa, vist:dyr&&dyr.vist, deig:dyr&&dyr.deig,
                      frase:waterTempPhrase(), setning:deigTempSetning() };
      // 3) Aarsaken skal staa i tall, og lese fordeigen fra samme kilde som
      //    varmeregnskapet - ikke en parallell utregning.
      ut.sierAarsak = /Bare 75 av 325g vann er justerbart/.test(ut.dyrKlemt.setning);
      // 4) Ingen raad om aa gjoere det du allerede har gjort.
      sett('poolish','annen',26,0.3);
      ut.paa30 = { setning:deigTempSetning(), nevner30:/30 %-varianten/.test(deigTempSetning()) };
      sett('poolish','annen',26,0.5);
      ut.paa50nevner30 = /30 %-varianten/.test(deigTempSetning());
      // v0.805: tempereringsstegets tall regnes naa av deigTempUtenTemperering().
      // Tallfeieren (r168) sjekker bare at prosaen SPORER til modellen - regner
      // modellen feil, stemmer de jo overens om feilen. Derfor fryses fysikken
      // her: haandregnet fasit for 500g/22°/Ankarsrum/50 %/3° skap er 13,7°C
      // (E/C + 4 friksjon), og varmeandelen 66 %. Maalt for mutasjonene som
      // slapp gjennom feieren: uten friksjon 9,7; med temperert fordeig ~19.
      sett('poolish','ankarsrum',22);
      S.poolishCold=true; S.poolishH=36; _q10Memo={k:null,v:null};
      ut.utenTemp  = +deigTempUtenTemperering().toFixed(1);
      ut.varmeandel = poolishVarmeandelPct();
      Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
      window._lang=sv.l;
      return ut;
    }""")
    ok167 = (
      # Ordene foelger tallet, og lyver ikke om det.
      r167.get('kaldTall') == 4 and 'kjøleskapet' in (r167.get('kaldFrase') or '')
      and r167.get('kjoligTall') == 15 and 'kjølig' in (r167.get('kjoligFrase') or '') # v0.824: 17->15, kick-leddet i standard
      and r167.get('bigaTall') == 14 and 'springen' in (r167.get('bigaFrase') or '')
      and r167.get('ingenLoegn') is True
      and r167.get('uliktOrd') is True
      # Klemt, men gratis: tallet staar, ingen advarsel.
      and (r167.get('gratisKlemt') or {}).get('klemt') is True
      and (r167.get('gratisKlemt') or {}).get('varsel') is False
      and 'rekker ikke' not in ((r167.get('gratisKlemt') or {}).get('frase') or '')
      # Klemt og dyrt: begge stedene sier fra, og tallene er de ekte.
      and (r167.get('dyrKlemt') or {}).get('raa') == -53
      and (r167.get('dyrKlemt') or {}).get('vist') == 4
      and (r167.get('dyrKlemt') or {}).get('deig') == 31
      and 'rekker ikke helt her' in ((r167.get('dyrKlemt') or {}).get('frase') or '')
      and r167.get('sierAarsak') is True
      # Ingen raad om aa velge 30 % naar du staar paa 30 %.
      and (r167.get('paa30') or {}).get('nevner30') is False
      and r167.get('paa50nevner30') is True
      # Fysikken i tempereringsstegets regnede tall.
      and abs((r167.get('utenTemp') or 0) - 13.7) < 0.2
      and r167.get('varmeandel') == 66)
    results.append(('water_temperature_words_match_the_number_and_admit_the_limit', ok167, r167))

    # v0.802 (tallfeieren): meldt inn som moenster, ikke enkeltsak — «det dukker
    # ofte opp veldig enkle feil i oppskriften». Og det stemmer: «Poolish · 54
    # timer» (v0.793), «kjoelig eller romtemperert (anbefalt ca. 4°C)» (v0.800)
    # og 55-gradersvannet var alle SAMME klasse: ett tall i prosaen, et annet i
    # planen. Hver ble funnet av brukeren, én om gangen.
    #
    # Denne testen leser HVERT tall i HVER stegtekst (desc/why/tip/substeps)
    # over 12 scenarioer og krever at det kan spores til planens egne verdier:
    # oppskriften, splittene, pc(), temperaturmodellen, varighetene — pluss en
    # KOMMENTERT liste over bevisste konstanter (ovnstemperaturer, HOPTS-kurven,
    # kjoeleskapssoner). Feilretningen er valgt med vilje: et nytt bevisst tall
    # gir falsk ALARM som maa legges til med kommentar — aldri et stille hull.
    #
    # Unntakene under er de tre kjente literalene, og listen sammenlignes
    # EKSAKT: forsvinner en av dem fra prosaen, feiler testen ogsaa — aerlig
    # begge veier, som r157.
    r168 = page.evaluate("""() => {
      const sv={}; Object.keys(S).forEach(k=>sv[k]=S[k]); const svLang=window._lang;
      window._lang='no';
      const SCEN=[
        {n:'standard 500/65',  s:{method:'standard',cold:48}},
        {n:'standard 800/70',  s:{method:'standard',cold:72,mel:800,hydro:70}},
        {n:'poolish 50% rom',  s:{method:'poolish',poolishH:14,poolishCold:false,cold:32}},
        {n:'poolish 30% rom',  s:{method:'poolish',poolishH:18,poolishCold:false,cold:24,poolishAndel:0.3}},
        {n:'poolish 50% kald', s:{method:'poolish',poolishH:36,poolishCold:true,cold:24}},
        {n:'biga',             s:{method:'biga',bigaH:18,cold:48}},
        {n:'mania',            s:{method:'mania'}},
        {n:'hurtig',           s:{method:'hurtig',hurtigH:4}},
        {n:'kveld',            s:{method:'kveld',kveldH:10}},
        {n:'ingenelting',      s:{type:'ingenelting'}},
        {n:'chicago biga',     s:{method:'biga',type:'chicago',bigaH:18,cold:72,mel:600,hydro:60}},
        {n:'NY vanlig ovn',    s:{method:'standard',type:'newyork',cold:48,oven:'vanlig'}},
      ];
      const funn=[];
      SCEN.forEach(sc=>{
        try{
          Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
          S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
          S.kjokkenmaskin='ankarsrum'; S.oven='pizza'; S.mode='start'; S.gjaertest=false;
          S.meltype='couco';
          Object.assign(S, sc.s);
          _q10Memo={k:null,v:null};
          const r=recipeFor();
          const steps=stepsForAnchor(new Date(2026,7,14,10,0));
          const ok=new Set();
          const till=v=>{ if(v==null||isNaN(v)) return;
            [Math.round(v),Math.floor(v),Math.ceil(v),+(+v).toFixed(1),+(+v).toFixed(2)]
              .forEach(x=>ok.add(x)); };
          // Oppskriften og alt som avledes av den
          ['flour','water','salt','oil','butter','sugar','yDry','yFresh','hydro'].forEach(k=>till(r[k]));
          try{ const pz=pc(); [pz.count,pz.perPizza,pz.melPer,pz.totalDough].forEach(till); }catch(e){}
          const yw=Math.max(10,Math.round(r.water*0.06)); till(yw); till(r.water-yw);   // gjaervann
          till(60); till(r.water-60);                                                    // kickstartvann
          try{ const sp=poolishSplit(r); [sp.pool,sp.rest,sp.restMel].forEach(till); }catch(e){}
          try{ const m=maniaRecipe(); Object.keys(m).forEach(k=>till(m[k])); }catch(e){}
          try{ till(Math.round(r.flour*0.6)); till(Math.round(r.flour*0.6*0.44));       // biga-splitten
               till(Math.round(r.water-Math.round(r.flour*0.6*0.44))); till(Math.round(r.flour*0.4)); }catch(e){}
          // Temperaturmodellen
          till(S.temp); till(S.fridgeC); till(calcWaterTempC(23));
          till(Math.round(deigTempC(calcWaterTempC(23)))); till(19);                     // hurtigs eget vann
          // v0.805: tempereringsstegets tall regnes naa - og faar dermed kilder her
          try{ till(Math.round(deigTempUtenTemperering())); }catch(e){}
          try{ till(poolishVarmeandelPct()); till(Math.round(poolishAndel()*100)); }catch(e){}
          // Varigheter — planens egne
          steps.forEach(st=>{ till(st.dur); till(Math.round((st.dur||0)/60)); till(+((st.dur||0)/60).toFixed(1)); });
          [S.cold,S.poolishH,S.bigaH,S.hurtigH,S.kveldH].forEach(till);
          till(rtM(60)); till(Math.round(rtM(60)*1.5)); till(Math.round(totalFermentHours()));
          try{ till(poolishTemperMin()); till(Math.round(poolishTemperMin()/60)); }catch(e){}
          // F38 (v0.845): stekevinduet ved flere pizzaer — etterhevingssteget
          // nevner det via fmtHM, saa begge komponentene er kilder.
          try{ const v=stekevinduMin(); till(v); till(Math.floor(v/60)); till(v%60); }catch(e){}
          // Bevisste konstanter — hver med grunn:
          // 2..7: kjoeleskapssoner · 18/21: PREF_VANN · 22-24: deigbaandet ·
          // 250/430/450: ovner · 90/120: sekunder · 40/43: kickstart · 45: vanlig
          // ovn-oppvarming · HOPTS-kurven: ovn per hevelengde · 280: chicago-ovn
          [1,2,3,4,5,6,7,8,9,10,12,15,16,20,21,18,22,23,24,25,30,40,43,44,45,50,60,64,90,120,250,430,450].forEach(till);
          try{ HOPTS.forEach(o=>{ till(parseInt(o.tp)); till(parseInt(o.tv)); }); }catch(e){}
          if(S.type==='chicago') till(280);
          steps.forEach(st=>{
            const tekst=[st.desc||'',st.why||'',st.tip||'',(st.substeps||[]).join(' · ')].join(' ¦ ');
            const rx=/(\\d+(?:[.,]\\d+)?)\\s*(g\\b|°C|timer?\\b|min\\b|%|sek\\b|stk\\b)/g;
            let m;
            while((m=rx.exec(tekst))){
              const v=parseFloat(m[1].replace(',','.'));
              if(!ok.has(v) && !ok.has(Math.round(v)))
                funn.push(sc.n+' | '+st.title+' | '+m[1]+m[2]);
            }
          });
        }catch(e){ funn.push(sc.n+' | FEIL | '+String(e).slice(0,80)); }
      });
      Object.keys(sv).forEach(k=>S[k]=sv[k]); window._lang=svLang; _q10Memo={k:null,v:null};
      return funn.sort();
    }""")
    # Kjente literaler — EKSAKT liste, ikke tak. Etter v0.805 staar bare
    # Mania-avskriften igjen («gaa ikke over 26, aldri over 28»), frosset med
    # vilje (v0.759) og skal IKKE koples til modellen. 13°C-hardkoden i
    # tempereringssteget regnes naa av deigTempUtenTemperering() — idealtilstand:
    # de eneste literalene som gjenstaar, er avskrift med vilje.
    UNNTAK = sorted([
        'mania | Bland hoveddeig | 26°C',
        'mania | Bland hoveddeig | 28°C',
    ])
    ok168 = (r168 == UNNTAK)
    results.append(('every_number_in_the_prose_traces_to_the_plan', ok168,
                    {'uventede': [x for x in r168 if x not in UNNTAK],
                     'savnede': [x for x in UNNTAK if x not in r168]}))

    # v0.805-runden, bestilt eksplisitt: «Lag test paa at prosa tekst eller steg
    # har samme innhold som ingrediensene. Avvik der maa rettes.»
    #
    # Strengere enn tallfeieren (r168): den sjekker at hvert tall SPORER til en
    # kilde — denne sjekker at stegenes tilsetninger SUMMERER til
    # ingredienslista, per ingrediens. Det er klassen som fanget restMel-buggen
    # (200g mel borte ved 30 % andel, v0.787): hvert tall fantes, men summen
    # stemte ikke.
    #
    # Parseren skiller tilsetninger fra omtale: «hold av 20g» er en reservasjon
    # (de 20 grammene telles naar de faktisk tilsettes i neste steg), «(hvorav
    # 167g mel)» og «à 280g» er per-emne-informasjon, «Resten av vannet (265g)
    # tilsettes i neste steg» er en fremoverreferanse, og «(ca. 500g mel per
    # langpanne)» er per-panne-info. Foerste kjoering fant fem avvik — ALLE var
    # parserhull, ingen var appfeil: stegene summerte riktig i alle 12
    # scenarioene. Vakten er der for at det skal forbli slik.
    r169 = page.evaluate("""() => {
      const sv={}; Object.keys(S).forEach(k=>sv[k]=S[k]); const svLang=window._lang;
      window._lang='no';
      const SCEN=[
        {n:'standard 500/65',  s:{method:'standard',cold:48}},
        {n:'standard 800/70',  s:{method:'standard',cold:72,mel:800,hydro:70}},
        {n:'poolish 50% rom',  s:{method:'poolish',poolishH:14,poolishCold:false,cold:32}},
        {n:'poolish 30% rom',  s:{method:'poolish',poolishH:18,poolishCold:false,cold:24,poolishAndel:0.3}},
        {n:'poolish 50% kald', s:{method:'poolish',poolishH:36,poolishCold:true,cold:24}},
        {n:'biga',             s:{method:'biga',bigaH:18,cold:48}},
        {n:'mania',            s:{method:'mania'}},
        {n:'hurtig',           s:{method:'hurtig',hurtigH:4}},
        {n:'kveld',            s:{method:'kveld',kveldH:10}},
        {n:'ingenelting',      s:{type:'ingenelting'}},
        {n:'chicago biga',     s:{method:'biga',type:'chicago',bigaH:18,cold:72,mel:600,hydro:60}},
        {n:'NY vanlig ovn',    s:{method:'standard',type:'newyork',cold:48,oven:'vanlig'}},
      ];
      const funn=[];
      const num=x=>parseFloat(String(x).replace(',','.'));
      SCEN.forEach(sc=>{
        try{
          Object.keys(DEF).forEach(k=>S[k]=DEF[k]);
          S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.fridgeC=3;
          S.kjokkenmaskin='ankarsrum'; S.oven='pizza'; S.mode='start'; S.gjaertest=false;
          S.meltype='couco';
          Object.assign(S, sc.s);
          _q10Memo={k:null,v:null};
          const r=recipeFor();
          const steps=stepsForAnchor(new Date(2026,7,14,10,0));
          const sum={mel:0,vann:0,salt:0,gjaer:0,olje:0,smor:0,sukker:0};
          steps.forEach(st=>{
            let d=st.desc||'';
            d=d.replace(/hold av \\d+(?:[.,]\\d+)?g(?: vann)?/g,'')
               .replace(/\\(hvorav [^)]*\\)/g,'')
               .replace(/à (?:ca\\. )?\\d+(?:[.,]\\d+)?g/g,'')
               .replace(/Resten av vannet \\(\\d+g\\) tilsettes i neste steg\\./g,'')
               // v0.851: den kjedebevisste varianten er like lite en tilsetning —
               // den PEKER på vann som alt er talt i autolysesteget.
               .replace(/Gjærblandingen helles i bollen i neste steg — resten av vannet \\(\\d+g\\) er allerede i deigen fra autolysen\\./g,'')
               .replace(/\\(ca\\. \\d+(?:[.,]\\d+)?g mel per [^)]*\\)/g,'');
            const tell=(rx,felt)=>{ let m; while((m=rx.exec(d))) sum[felt]+=num(m[1]); };
            tell(/(\\d+(?:[.,]\\d+)?)g\\s+(?:kjølig |kaldt |lunkent |iskaldt |romtemperert |eller )*vann(?![a-zæøå])/g,'vann');
            tell(/vannet \\((\\d+(?:[.,]\\d+)?)g/g,'vann');
            tell(/de (\\d+(?:[.,]\\d+)?)g vannet/g,'vann');
            tell(/(\\d+(?:[.,]\\d+)?)g\\s+mel/g,'mel');
            tell(/(\\d+(?:[.,]\\d+)?)g\\s+salt/g,'salt');
            tell(/(\\d+(?:[.,]\\d+)?)g\\s+(?:tørrgjær|fersk gjær)/g,'gjaer');
            tell(/(\\d+(?:[.,]\\d+)?)g\\s+(?:oliven)?olje/g,'olje');
            tell(/(\\d+(?:[.,]\\d+)?)g\\s+(?:smeltet )?smør/g,'smor');
            tell(/(\\d+(?:[.,]\\d+)?)g\\s+sukker/g,'sukker');
          });
          const fasit={mel:r.flour, vann:r.water, salt:r.salt, gjaer:r.yDry,
                       olje:r.oil||0, smor:r.butter||0, sukker:r.sugar||0};
          Object.keys(fasit).forEach(k=>{
            // 1g slingring: splittene rundes hver for seg (Math.round paa
            // biga-vannet o.l.), saa summen kan avvike med under ett gram.
            if(Math.abs(sum[k]-fasit[k])>1.01)
              funn.push(sc.n+' | '+k+': steg '+(+sum[k].toFixed(2))+' vs liste '+fasit[k]);
          });
        }catch(e){ funn.push(sc.n+' | FEIL: '+String(e).slice(0,100)); }
      });
      Object.keys(sv).forEach(k=>S[k]=sv[k]); window._lang=svLang; _q10Memo={k:null,v:null};
      return funn.sort();
    }""")
    ok169 = (r169 == [])
    results.append(('step_additions_sum_to_the_ingredient_list', ok169, r169))

    # v0.811: passive steg sa «1 time venting» under en tittel som allerede sa
    # «Romtemperaturheving» — deigen hever, du venter, og ordet leste som at
    # ingenting skjer (meldt inn fra prod, v0.810-skjermbilde). Valgt løsning A:
    # passive steg viser bare varigheten, og «aktivt»-merket på de aktive
    # stegene bærer skillet alene. Fryser begge retninger: ordet borte fra
    # tidslinjen (begge språk), varigheten fortsatt synlig, «aktivt» fortsatt
    # på plass på PC.
    r170 = page.evaluate("""() => {
      resetTestState();
      S.type='napoletana'; S.method='standard'; S.mel=500; S.hydro=65;
      S.cold=48; S.temp=22; S.mode='end';
      setLayout('pc'); gen();
      const no = document.getElementById('main').innerHTML;
      window._lang='en'; gen();
      const en = document.getElementById('main').innerHTML;
      window._lang='no'; gen();
      return {
        ventingBorte: !no.includes(' venting'),
        waitingBorte: !en.includes(' waiting'),
        varighetVises: /·\\s*1 time/.test(no),
        aktivtBeholdt: no.includes(' min aktivt')
      };
    }""")
    ok170 = all(r170.values())
    results.append(('passive_steps_show_bare_duration_active_keep_their_mark', ok170, r170))

    # v0.812: Hurtigdeigens kickstart ber om 60g vann paa 40-43°C, men
    # varmebalansen bokforte ALT vannet paa den beregnede temperaturen — samme
    # vann sto med to temperaturer i to steg, og aa folge planen bokstavelig ga
    # ~26,5°C deig der planen lovet 24 (funnet i DEL 1-gjennomgang av en ekte
    # plan, 16.08.2026). Naa er kickstartvannet et fast ledd i deigKomponenter.
    # Fryser: (1) fikspunktet 15°C restvann for gjennomgangsscenarioet,
    # (2) aerlighetssjekken — aa BOKSTAVELIG blande 60g @ midtpunktet + resten
    # @ anbefalt temperatur lander paa ~24°C (regnet uavhengig i testen, ikke
    # via deigTempC), (3) prosa==modell i steg 2 (to dommere), og (4) at de
    # andre metodene staar urort paa sine gamle verdier.
    r171 = page.evaluate("""() => {
      resetTestState();
      S.kjokkenmaskin='ankarsrum'; S.gjaer='torr'; S.mode='start';
      S.method='hurtig'; S.type='napoletana'; S.mel=500; S.hydro=62; S.temp=20; S.hurtigH=8;
      const wt=calcWaterTempC();
      const deig=deigTempC(wt);
      const st=hurtigSteps(new Date('2026-08-16T07:44:00')).steps;
      const m=(st[1].desc.match(/\\((\\d+)g, (\\d+)°C\\)/)||[]).slice(1);
      // uavhengig varmebalanse: mel 20°C + kickstart @ KICK_TEMP-midtpunkt +
      // rest @ wt + Ankarsrum-friksjon — ren aritmetikk, ingen appfunksjoner
      const wk=kickVannG(), w=Math.round(S.mel*S.hydro/100);
      const C=0.5*1.8 + wk/1000*4.186 + (w-wk)/1000*4.186;
      const E=0.5*1.8*20 + wk/1000*4.186*(KICK_TEMP.mn+KICK_TEMP.mx)/2 + (w-wk)/1000*4.186*wt;
      const bokstavelig=E/C+4;
      const kickTekst=st[0].desc.includes(`${KICK_TEMP.mn}–${KICK_TEMP.mx}°C`);
      S.method='standard'; S.hydro=65; S.temp=22; const stdWt=calcWaterTempC();
      S.method='kveld'; const kveldWt=calcWaterTempC();
      S.method='poolish'; S.poolishCold=false; S.poolishH=14; const poolishWt=calcWaterTempC();
      return { wt, deig:Math.round(deig*100)/100, proseVann:m[0], proseTemp:m[1],
               bokstavelig:Math.round(bokstavelig*100)/100, kickTekst, wk,
               stdWt, kveldWt, poolishWt };
    }""")
    ok171 = (
      r171['wt'] == 15 and
      abs(r171['deig'] - 24) <= 0.2 and
      abs(r171['bokstavelig'] - 24) <= 0.2 and
      r171['proseVann'] == '250' and int(r171['proseTemp']) == r171['wt'] and
      r171['kickTekst'] and r171['wk'] == 60 and
      r171['stdWt'] == 17 and r171['kveldWt'] == 17 and r171['poolishWt'] == 8 # v0.824: std/kveld fikk kick-ledd (19->17); poolish urort
    )
    results.append(('kickstart_water_heat_is_booked_and_the_rest_compensates', ok171, r171))

    # v0.813 (skisse A): − / + paa Steketid-raden i Tidsplan-toppen forskyver
    # HELE planen i kvarters steg (meldt inn fra et ekte bak). Fryser at
    # forskyvningen er REN: hvert steg flytter noeyaktig like mye, varighetene
    # er uendret, og ankerfeltene (mob-ed/mob-et — samme felt Planlegging
    # leser) foelger med. Knappene finnes KUN i «spis kl.»-modus; «starter
    # naa» har ingen tid aa flytte, og der er skyvAnker en no-op.
    r172 = page.evaluate("""() => {
      resetTestState();
      setLayout('mob');
      S.type='napoletana'; S.method='hurtig'; S.hurtigH=8; S.mel=500; S.hydro=62;
      S.temp=20; S.gjaer='torr'; S.mode='end';
      document.getElementById('mob-ed').value='2026-08-16';
      document.getElementById('mob-et').value='17:00';
      window._planChosen=true;
      mobShowTab('plan'); mobGen();
      const iso=s=>s.map(x=>new Date(x.at).getTime());
      const foer=iso(window._steps), durFoer=window._steps.map(s=>s.dur||0);
      const html1=document.getElementById('mob-plan-content').innerHTML;
      skyvAnker(-15); skyvAnker(-15);
      const etter=iso(window._steps);
      const skift=[...new Set(etter.map((t,i)=>(t-foer[i])/60000))];
      const feltT=document.getElementById('mob-et').value;
      S.mode='start'; mobGen();
      const html2=document.getElementById('mob-plan-content').innerHTML;
      skyvAnker(-15);
      const noop=document.getElementById('mob-et').value===feltT;
      S.mode='end';
      return { skift, feltT,
               durUendret: JSON.stringify(durFoer)===JSON.stringify(window._steps.map(s=>s.dur||0)),
               knapperEnd: html1.includes('skyvAnker(-15)') && html1.includes('skyvAnker(15)'),
               knapperStart: html2.includes('skyvAnker('),
               noop };
    }""")
    ok172 = (
      r172['skift'] == [-30] and r172['feltT'] == '16:30' and
      r172['durUendret'] and r172['knapperEnd'] and
      not r172['knapperStart'] and r172['noop']
    )
    results.append(('plan_shift_buttons_move_everything_together_end_mode_only', ok172, r172))

    # v0.815: aktivt deig-kort — navnekolonnen manglet flex:1/min-width:0 og
    # navnebryting (Ferdige-kortet hadde det), saa et langt ettords-navn
    # («Søndagpizza») malte seg under Aapne-knappen. Meldt inn med
    # skjermbilde. Fryses med EKTE geometri, og breddene er KALIBRERT mot
    # den gamle markupen: ved 360px var det plass nok til at buggen ikke
    # syntes — ved 280px (og ved ekstra langt navn paa 360px) overlappet
    # den gamle markupen maalt. En test som ikke feiler paa buggen den skal
    # fange, tester ingenting.
    r173 = page.evaluate("""() => {
      const prov=(bredde,navn)=>{
        const bake={id:'t1',name:navn,status:'active',favorite:false,
                    config:{type:'napoletana',method:'hurtig',hydro:62,cold:48},
                    anchorMode:'start',anchorISO:new Date('2026-08-16T09:47:00').toISOString(),savedBy:'Rune'};
        const holder=document.createElement('div');
        holder.style.cssText=`position:fixed;top:0;left:0;width:${bredde}px;background:#fff;z-index:9999`;
        holder.innerHTML=bakeCardHTML(bake,true);
        document.body.appendChild(holder);
        const knapp=[...holder.querySelectorAll('button')].find(x=>/Åpne|Open/.test(x.textContent));
        const navnEl=[...holder.querySelectorAll('div')].find(x=>x.textContent.startsWith(navn)&&x.style.fontWeight==='600');
        let res={fantBegge:!!(knapp&&navnEl)};
        if(res.fantBegge){
          const a=navnEl.getBoundingClientRect(), c=knapp.getBoundingClientRect();
          res.overlapp=!(a.right<=c.left||c.right<=a.left||a.bottom<=c.top||c.bottom<=a.top);
          res.navnSynlig=a.width>50;
        }
        holder.remove();
        return res;
      };
      return { smal:prov(280,'Søndagpizzaekstralang'),
               langtNavn:prov(360,'Søndagpizzaekstraekstraekstralang') };
    }""")
    ok173 = all(
      r173[k].get('fantBegge') and r173[k].get('overlapp') is False and r173[k].get('navnSynlig')
      for k in ('smal','langtNavn')
    )
    results.append(('active_dough_card_name_never_paints_under_the_buttons', ok173, r173))

    # v0.816: en gjenaapnet, START-forankret deig gled til «naa» — mobilens
    # start-anker var alltid live nåtid, og feltene openBake skrev til
    # finnes ikke i mobil-layouten (meldt inn: «Søndagspizza» lagret 09:47,
    # gjenaapnet 12:43 → hele tidsplanen forskjoevet tre timer). Naa huskes
    # deigens lagrede anker (window._activeAnchorISO), og alt som lukker
    # deigen eller lager en NY plan rydder det. Fryser hele kontrakten:
    # gjenaapning treffer 09:47, regenerering flytter ingenting, lukking og
    # wizFinish rydder, og end-forankret deig setter aldri startanker.
    r174 = page.evaluate("""() => {
      resetTestState();
      setLayout('mob');
      const bake={id:'sp1',name:'Søndagspizza',status:'active',favorite:false,
                  ownerId:currentUserId(),
                  config:{type:'napoletana',method:'hurtig',hurtigH:8,mel:500,hydro:62,temp:22,gjaer:'torr',kjokkenmaskin:'ankarsrum',oven:'pizza',meltype:'doppio_zero'},
                  anchorMode:'start',anchorISO:'2026-08-16T09:47:00',
                  checkedSteps:[],checkedIngredients:[]};
      window._bakesCache=[bake];
      openBake('sp1');
      const s1=window._steps||[];
      const foerste=new Date(s1[0].at);
      const gjenaapnetRiktig=foerste.getHours()===9&&foerste.getMinutes()===47;
      mobGen();
      const stabil=new Date((window._steps||[])[0].at).getTime()===foerste.getTime();
      closeActiveDeig();
      const ryddetVedLukk=window._activeAnchorISO===null;
      const naaErNaa=Math.abs(mobGetAnchor('s').getTime()-Date.now())<5000;
      openBake('sp1');
      const satt=window._activeAnchorISO==='2026-08-16T09:47:00';
      wizFinish();
      const ryddetVedNyPlan=window._activeAnchorISO===null;
      window._bakesCache=[{...bake,id:'sp2',anchorMode:'end',anchorISO:'2026-08-16T17:00:00'}];
      openBake('sp2');
      const endSetterIkke=window._activeAnchorISO===null;
      closeActiveDeig(); window._bakesCache=[];
      return {gjenaapnetRiktig, stabil, ryddetVedLukk, naaErNaa, satt, ryddetVedNyPlan, endSetterIkke};
    }""")
    ok174 = all(r174.values())
    results.append(('reopened_dough_keeps_its_saved_start_anchor', ok174, r174))

    # v0.862: en lagret deig du holder paa med kommer opp AV SEG SELV ved neste
    # appaapning — helt til du sier Ferdig eller Lukk (Runes bestilling, ordrett).
    # Kvitteringen er localStorage-noekkelen pizzaAktivDeig. Fryser kontrakten:
    # aapning/lagring setter den, Lukk/Ferdig/sletting rydder den, gjenopptak
    # aapner kun EGEN, AKTIV deig, og uten nett beholdes kvitteringen stille
    # til neste aapning i stedet for aa ryddes.
    r175 = page.evaluate("""async () => {
      resetTestState();
      setLayout('mob');
      const bake={id:'ra1',name:'Lørdagspizza',status:'active',favorite:false,
                  ownerId:currentUserId(),
                  config:{type:'napoletana',method:'kveld',kveldH:10,mel:500,hydro:65,temp:22,gjaer:'torr',kjokkenmaskin:'ankarsrum',oven:'pizza',meltype:'doppio_zero'},
                  anchorMode:'end',anchorISO:'2026-08-16T17:00:00',
                  checkedSteps:[],checkedIngredients:[]};
      const ekteFetch=fetchBakes;
      try{
        window._bakesCache=[bake]; openBake('ra1');
        const kvittertVedAapning=localStorage.getItem('pizzaAktivDeig')==='ra1';
        closeActiveDeig();
        const ryddetVedLukk=localStorage.getItem('pizzaAktivDeig')===null;
        localStorage.setItem('pizzaAktivDeig','ra1');
        fetchBakes=async()=>[bake];
        const aapnet=await gjenopptaAktivDeig();
        const gjenopptatt=aapnet===true && window._activeDeigId==='ra1' && S.method==='kveld';
        closeActiveDeig();
        localStorage.setItem('pizzaAktivDeig','ra1');
        fetchBakes=async()=>[{...bake,status:'finished'}];
        const ferdigRyddet=(await gjenopptaAktivDeig())===false
          && localStorage.getItem('pizzaAktivDeig')===null && !window._activeDeigId;
        localStorage.setItem('pizzaAktivDeig','ra1');
        fetchBakes=async()=>null;
        const beholdtOffline=(await gjenopptaAktivDeig())===false
          && localStorage.getItem('pizzaAktivDeig')==='ra1';
        try{ localStorage.removeItem('pizzaAktivDeig'); }catch(e){}
        window._bakesCache=[{...bake,id:'ra2',ownerId:'noen-andre',savedBy:'Noen Andre'}];
        openBake('ra2');
        const andresSetterIkke=localStorage.getItem('pizzaAktivDeig')===null;
        return {kvittertVedAapning,ryddetVedLukk,gjenopptatt,ferdigRyddet,beholdtOffline,andresSetterIkke};
      } finally {
        fetchBakes=ekteFetch;
        try{ localStorage.removeItem('pizzaAktivDeig'); }catch(e){}
        closeActiveDeig(); window._bakesCache=[];
      }
    }""")
    ok175 = all(r175.values())
    results.append(('saved_dough_reopens_on_next_visit_until_done_or_closed', ok175, r175))

    # v0.867: notatet bor der du baker (Runes innspill). Naar en lagret deig er
    # aapen, viser mobilens stegside deigens notat (forhaandsutfylt fra cachen)
    # med lagring via samme saveDeigNote som Deiger-fanen — og med EGNE
    # element-id-er, siden Deiger-fanens felt ligger skjult i samme DOM.
    # Uten aapen deig finnes feltet ikke.
    r176 = page.evaluate("""() => {
      resetTestState();
      setLayout('mob');
      const bake={id:'n1',name:'Notatpizza',status:'active',favorite:false,
                  ownerId:currentUserId(),
                  config:{type:'napoletana',method:'kveld',kveldH:10,mel:500,hydro:65,temp:22,gjaer:'torr',kjokkenmaskin:'ankarsrum',oven:'pizza',meltype:'doppio_zero'},
                  anchorMode:'end',anchorISO:'2026-08-16T17:00:00',
                  checkedSteps:[],checkedIngredients:[],note:'Husk: litt mindre salt neste gang'};
      try{
        window._bakesCache=[bake]; openBake('n1');
        const felt=document.getElementById('mob-plan-note-input');
        const visesMedNotat=!!felt && felt.value==='Husk: litt mindre salt neste gang';
        const egenId=!felt || felt!==document.getElementById('mob-deig-note-input');
        const lagrerTilRiktigPar=document.getElementById('mob-plan-content').innerHTML
          .includes("saveDeigNote('mob-plan-note-input','mob-plan-note-status')");
        // v0.868: med deig åpen skal plan-knappen si «Oppdater deig» — den
        // oppdaterer DEIGEN og skal ikke kunne forveksles med «Lagre notat».
        const knappSierOppdater=(document.getElementById('mob-savebake-btn')||{textContent:''})
          .textContent.includes('Oppdater deig');
        closeActiveDeig();
        const borteUtenDeig=!document.getElementById('mob-plan-note-input');
        const knappSierLagre=(document.getElementById('mob-savebake-btn')||{textContent:''})
          .textContent.includes('Lagre deig');
        return {visesMedNotat, egenId, lagrerTilRiktigPar, knappSierOppdater, borteUtenDeig, knappSierLagre};
      } finally {
        try{ localStorage.removeItem('pizzaAktivDeig'); }catch(e){}
        window._bakesCache=[];
      }
    }""")
    ok176 = all(r176.values())
    results.append(('plan_page_carries_the_dough_note', ok176, r176))

    # v0.869: «Aktive» i Deiger-lista kolliderte med «åpen/lukket» på stegsiden
    # (meldt inn: trykket Lukk, men deigen «står fortsatt åpen» under Mer).
    # Seksjonene heter nå Pågående/Ferdige — status på BAKSTEN, ikke skjermen.
    r177 = page.evaluate("""() => {
      resetTestState();
      setLayout('mob');
      const host=document.getElementById('mob-bakster-content');
      try{
        window._bakesCache=[{id:'p1',name:'Pågårpizza',status:'active',favorite:false,
          ownerId:currentUserId(),savedAt:'2026-08-16T09:00:00Z',
          config:{type:'napoletana',method:'standard',cold:24,mel:500,hydro:65,temp:22,gjaer:'torr',kjokkenmaskin:'ankarsrum',oven:'pizza',meltype:'doppio_zero'},
          anchorMode:'end',anchorISO:'2026-08-16T17:00:00',checkedSteps:[],checkedIngredients:[]}];
        host.innerHTML='<div id="mob-bakster-content-list"></div>';
        paintBakeList('mob-bakster-content');
        const html=host.innerHTML;
        return { sierPaagaaende: html.includes('Pågående'),
                 gammelOverskriftBorte: !/>\\s*Aktive\\s*</.test(html),
                 ferdigeStaar: html.includes('Ferdige') };
      } finally { window._bakesCache=[]; if(host) host.innerHTML=''; }
    }""")
    ok177 = all(r177.values())
    results.append(('dough_list_sections_say_in_progress_not_active', ok177, r177))

    # v0.870 (skisse B): den åpne deigen får et hjem øverst i Deiger-lista —
    # kort og notat i SAMME ramme (meldt inn: notatet øverst og kortet nede i
    # lista så ut som to forskjellige ting). Fryser kontrakten: rammen vises
    # med kort + forhåndsutfylt notat, deigen står IKKE dobbelt i seksjonene,
    # resten heter «Andre pågående», og etter Lukk er alt tilbake som før.
    r178 = page.evaluate("""() => {
      resetTestState();
      setLayout('mob');
      const felles={status:'active',favorite:false,ownerId:currentUserId(),
        config:{type:'napoletana',method:'kveld',kveldH:10,mel:500,hydro:65,temp:22,gjaer:'torr',kjokkenmaskin:'ankarsrum',oven:'pizza',meltype:'doppio_zero'},
        anchorMode:'end',anchorISO:'2026-08-16T17:00:00',checkedSteps:[],checkedIngredients:[]};
      const host=document.getElementById('mob-bakster-content');
      try{
        window._bakesCache=[
          {...felles,id:'h1',name:'Rammepizza',savedAt:'2026-08-16T09:00:00Z',note:'Masse bobler!'},
          {...felles,id:'h2',name:'Annenpizza',savedAt:'2026-08-15T09:00:00Z'},
        ];
        openBake('h1');
        host.innerHTML='<div id="mob-bakster-content-list"></div>';
        paintBakeList('mob-bakster-content');
        const h1=host.innerHTML;
        const ta=document.getElementById('mob-bakster-content-hjemme-note-input');
        const rammeMedNotat=h1.includes('Deigen du holder på med') && !!ta && ta.value==='Masse bobler!';
        const ikkeDobbelt=(h1.match(/Rammepizza/g)||[]).length===1;
        const andreSeksjon=h1.includes('Andre pågående') && h1.includes('Annenpizza');
        closeActiveDeig();
        host.innerHTML='<div id="mob-bakster-content-list"></div>';
        paintBakeList('mob-bakster-content');
        const h2=host.innerHTML;
        const rammeBorte=!h2.includes('Deigen du holder på med');
        const vanligSeksjon=h2.includes('Pågående') && !h2.includes('Andre pågående')
          && (h2.match(/Rammepizza/g)||[]).length===1;
        return {rammeMedNotat, ikkeDobbelt, andreSeksjon, rammeBorte, vanligSeksjon};
      } finally {
        try{ localStorage.removeItem('pizzaAktivDeig'); }catch(e){}
        window._bakesCache=[]; if(host) host.innerHTML='';
      }
    }""")
    ok178 = all(r178.values())
    results.append(('open_dough_gets_a_home_with_its_note_in_the_list', ok178, r178))

    # v0.871: Ferdig-dialogen skal vise svaret UMIDDELBART fra lokal cache —
    # blob-listing kan henge etter PATCH, og refetchen rett etter lagring viste
    # gammel post (meldt inn: bildet «kom ikke opp», stjernene sto grå, måtte
    # inn og ut av fanen). Fryser: etter confirmFinishBake er cachen oppdatert
    # (status/rating/photo) og kortet malt med stjerner og bilde — UTEN at noen
    # GET har hentet lista på nytt (fetch-stubben under feiler på GET med vilje).
    r179 = page.evaluate("""async () => {
      resetTestState();
      setLayout('mob');
      const host=document.getElementById('mob-bakster-content');
      const ekteFetch=window.fetch;
      try{
        window._bakesCache=[{id:'f1',name:'Bildepizza',status:'active',favorite:false,
          ownerId:currentUserId(),savedAt:'2026-08-16T09:00:00Z',
          config:{type:'napoletana',method:'kveld',kveldH:10,mel:500,hydro:65,temp:22,gjaer:'torr',kjokkenmaskin:'ankarsrum',oven:'pizza',meltype:'doppio_zero'},
          anchorMode:'end',anchorISO:'2026-08-16T17:00:00',checkedSteps:[],checkedIngredients:[]}];
        host.innerHTML='<div id="mob-bakster-content-list"></div>';
        // PATCH lykkes; GET feiler med vilje — malingen skal aldri trenge den.
        window.fetch=async(url,opts)=>{
          if(opts && opts.method==='PATCH') return {ok:true, json:async()=>({ok:true})};
          return {ok:false, status:599, json:async()=>({})};
        };
        finishBakePrompt('f1'); // setter modulens _finishBakeId og åpner dialogen
        window._pendingRating=4;
        window._pendingPhoto='data:image/jpeg;base64,TESTBILDE';
        await confirmFinishBake(false, false);
        const b=window._bakesCache.find(x=>x.id==='f1');
        const cacheOppdatert=!!b && b.status==='finished' && b.rating===4
          && b.photo==='data:image/jpeg;base64,TESTBILDE' && !!b.finishedAt;
        const html=host.innerHTML;
        const kortViserStraks=html.includes('★★★★☆') && html.includes('data:image/jpeg;base64,TESTBILDE')
          && html.includes('Bildepizza');
        const ingenCacheVask=window._bakesCache.length===1;
        return {cacheOppdatert, kortViserStraks, ingenCacheVask};
      } finally {
        window.fetch=ekteFetch;
        window._bakesCache=[]; if(host) host.innerHTML='';
        try{ closeFinishBakeModal(); }catch(e){}
      }
    }""")
    ok179 = all(r179.values())
    results.append(('finish_dialog_paints_photo_and_stars_immediately_from_cache', ok179, r179))

    # v0.872: Ferdige kort er kollapset som standard — navn, stjerner, miniatyr,
    # pil — og åpnes/lukkes med ett trykk (meldt inn: «ferdig pizza bør være et
    # klikk unna, og kollapse hvis vi trykker på den»). Hjemme-rammen tvinger
    # kortet åpent. Fryser også slør-unntaket for Mer-fanen: pre-interact-
    # gråskalaen avfarget alle bildene i bakeloggen (meldt inn med skjermbilde),
    # mens plan-fanene fortsatt SKAL ligge bak sløret.
    r180 = page.evaluate("""() => {
      resetTestState();
      setLayout('mob');
      const host=document.getElementById('mob-bakster-content');
      const haddeSlor=document.body.classList.contains('pre-interact');
      try{
        window._openFerdige=new Set();
        window._bakesCache=[{id:'k1',name:'Kollapspizza',status:'finished',favorite:false,
          ownerId:currentUserId(),savedAt:'2026-08-16T09:00:00Z',finishedAt:'2026-08-16T19:00:00Z',
          rating:4,photo:'data:image/jpeg;base64,MINIATYR',note:'HEMMELIGNOTAT',
          config:{type:'napoletana',method:'kveld',kveldH:10,mel:500,hydro:65,temp:22,gjaer:'torr',kjokkenmaskin:'ankarsrum',oven:'pizza',meltype:'doppio_zero'},
          anchorMode:'end',anchorISO:'2026-08-16T17:00:00',checkedSteps:[]}];
        host.innerHTML='<div id="mob-bakster-content-list"></div>';
        paintBakeList('mob-bakster-content');
        let h=host.innerHTML;
        const kollapset = h.includes('Kollapspizza') && h.includes('★★★★☆')
          && h.includes('data:image/jpeg;base64,MINIATYR')
          && !h.includes('HEMMELIGNOTAT') && !h.includes('deleteBakeConfirm');
        toggleFerdigKort('k1');
        h=host.innerHTML;
        const aapnet = h.includes('HEMMELIGNOTAT') && h.includes('deleteBakeConfirm')
          && h.includes('editRatingPrompt');
        toggleFerdigKort('k1');
        const lukket = !host.innerHTML.includes('HEMMELIGNOTAT');
        // Hjemme-rammen: kortet står åpent uten noe trykk (knappene er der).
        window._activeDeigId='k1';
        paintBakeList('mob-bakster-content');
        const hjemmeAapen = host.innerHTML.includes('Deigen du holder på med')
          && host.innerHTML.includes('editRatingPrompt');
        window._activeDeigId=null;
        // Slør-unntaket: Mer-fanen i farger, plan-fanene fortsatt bak sløret.
        document.body.classList.add('pre-interact');
        const merIFarger = getComputedStyle(host).filter==='none';
        const planEl=[...document.querySelectorAll('.mob-content')]
          .find(el=>!el.closest('#mob-tips') && !el.closest('#mob-beta'));
        const planBakSlor = !!planEl && getComputedStyle(planEl).filter.includes('grayscale');
        return {kollapset, aapnet, lukket, hjemmeAapen, merIFarger, planBakSlor};
      } finally {
        if(!haddeSlor) document.body.classList.remove('pre-interact');
        window._bakesCache=[]; window._openFerdige=new Set();
        window._activeDeigId=null; if(host) host.innerHTML='';
      }
    }""")
    ok180 = all(r180.values())
    results.append(('finished_cards_collapse_to_one_tap_and_more_tab_is_uncovered', ok180, r180))

    # v0.873: «Sist inne» stemples ved hver app-åpning (meldt inn: datoen i
    # admin-oversikten justerte seg aldri). checkAuthOnLoad skal sende POST
    # /api/users/seen med den lagrede id-en når brukeren alt er pålogget —
    # og IKKE sende noe når ingen er pålogget.
    r181 = page.evaluate("""() => {
      resetTestState();
      let _origUser=null; try{ _origUser=localStorage.getItem('pizzaUser'); }catch(e){}
      const ekteFetch=window.fetch;
      const kall=[];
      try{
        window.fetch=async(url,opts)=>{ kall.push({url:String(url), body:(opts&&opts.body)||''}); return {ok:true, json:async()=>({ok:true})}; };
        localStorage.setItem('pizzaUser', JSON.stringify({id:'user-sist-inne',name:'Rune'}));
        checkAuthOnLoad();
        const ping=kall.find(k=>k.url.includes('/api/users/seen'));
        const stempler = !!ping && ping.body.includes('user-sist-inne');
        kall.length=0;
        localStorage.removeItem('pizzaUser');
        checkAuthOnLoad();
        const stilleUtlogget = !kall.some(k=>k.url.includes('/api/users/seen'));
        return {stempler, stilleUtlogget};
      } finally {
        window.fetch=ekteFetch;
        try{ if(_origUser===null) localStorage.removeItem('pizzaUser'); else localStorage.setItem('pizzaUser',_origUser); }catch(e){}
      }
    }""")
    ok181 = all(r181.values())
    results.append(('app_open_stamps_last_seen_for_logged_in_user', ok181, r181))

    # v0.874: pizzacoach-promoen (skisse A+C) — ETT kort vist to steder.
    # A: engangskort etter innlogging (maybeVisCoachIntro, koblet i
    # authComplete, lås i localStorage). C: fast rad i Mer + PC-menyen som
    # åpner samme modal med kopier-adressen-knapp, oppsettssteg og guide.
    # Tonevakt: kortet sier «pizzahjernen» og nevner ALDRI ordet «MCP» —
    # teknikken hører hjemme i guiden, ikke i salgspraten.
    r182 = page.evaluate("""() => {
      resetTestState();
      const ut={};
      try{ localStorage.removeItem('pizzaCoachIntroVist'); }catch(e){}
      const m=document.getElementById('coach-modal');
      // C: radene finnes i Mer og PC-menyen
      ut.merRad=!!document.getElementById('mer-coach');
      ut.pcRad=!!document.getElementById('pc-menu-coach');
      // C: modalen åpner med fullt innhold
      window._lang='no'; openCoachModal();
      const h=document.getElementById('coach-body').innerHTML;
      ut.aapen=m&&m.style.display==='flex';
      ut.chatEksempel=h.includes('Hva rekker jeg til søndag 18?');
      ut.adresse=h.includes('ultimatepizza.netlify.app/api/mcp');
      ut.kopierKnapp=h.includes('kopierCoachAdresse');
      ut.guideLenke=h.includes('MCP.md');
      ut.oppsettSynlig=document.getElementById('coach-setup').style.display==='block';
      ut.toneUtenMcp=!h.replace(/MCP\\.md/g,'').includes('MCP') && h.includes('pizzahjernen');
      closeCoachModal();
      ut.lukket=m.style.display==='none';
      // A: intro vises én gang — oppsettet skjult bak «Vis meg hvordan»
      maybeVisCoachIntro();
      ut.introAapen=m.style.display==='flex';
      ut.introSkjulerOppsett=document.getElementById('coach-setup').style.display==='none';
      ut.introKnapper=document.getElementById('coach-body').innerHTML.includes('Vis meg hvordan');
      coachVisOppsett();
      ut.visHvordanAapner=document.getElementById('coach-setup').style.display==='block';
      closeCoachModal();
      maybeVisCoachIntro();
      ut.andreGangStille=m.style.display==='none';
      // A er koblet der den skal: i authComplete
      ut.koblet=String(authComplete).includes('maybeVisCoachIntro');
      // engelsk variant
      window._lang='en'; openCoachModal();
      ut.engelsk=document.getElementById('coach-body').innerHTML.includes('The app can talk');
      closeCoachModal(); window._lang='no';
      try{ localStorage.removeItem('pizzaCoachIntroVist'); }catch(e){}
      return ut;
    }""")
    ok182 = all(r182.values())
    results.append(('pizza_coach_promo_card_once_after_login_and_always_in_more', ok182, r182))

    # v0.875: admin kan flagge en bruker som «førstegang» (🧪-knapp per bruker).
    # Klienten: svaret på /seen med foerstegang:true nullstiller førstegangs-
    # merkene (pizzaUser, coach-kort, språk) og starter appen på nytt — men
    # rører IKKE pizzaAktivDeig (deigen skal stå der etter ny innlogging).
    r183 = page.evaluate("""async () => {
      resetTestState();
      const ut={};
      let _origUser=null; try{ _origUser=localStorage.getItem('pizzaUser'); }catch(e){}
      const ekteFetch=window.fetch, ekteOmstart=window.plasserOmstart;
      try{
        // Admin-kortet har 🧪-knappen
        renderAdminModal([{id:'u9',name:'Testbruker',createdAt:'2026-01-01T10:00:00Z',lastLoginAt:'2026-01-02T10:00:00Z'}]);
        ut.adminKnapp=document.getElementById('admin-modal-body').innerHTML.includes("adminFlaggFoerstegang('u9'");
        // Nullstillingen tar de tre merkene — og lar deig-kvitteringen stå
        localStorage.setItem('pizzaUser', JSON.stringify({id:'uX',name:'X'}));
        localStorage.setItem('pizzaCoachIntroVist','1');
        localStorage.setItem('pizzaLang','en');
        localStorage.setItem('pizzaAktivDeig','deig-42');
        foerstegangNullstill();
        ut.merkerBorte = !localStorage.getItem('pizzaUser') && !localStorage.getItem('pizzaCoachIntroVist') && !localStorage.getItem('pizzaLang');
        ut.deigStaar = localStorage.getItem('pizzaAktivDeig')==='deig-42';
        // Hele kjeden: app-åpning → /seen svarer foerstegang → nullstill + omstart
        let omstartet=false;
        window.plasserOmstart=()=>{ omstartet=true; };
        localStorage.setItem('pizzaUser', JSON.stringify({id:'uX',name:'X'}));
        localStorage.setItem('pizzaCoachIntroVist','1');
        window.fetch=async(url,opts)=>({ok:true, json:async()=>({ok:true, foerstegang:true})});
        checkAuthOnLoad();
        await new Promise(r=>setTimeout(r,0)); await new Promise(r=>setTimeout(r,0));
        ut.kjedeNullstilte = !localStorage.getItem('pizzaUser') && !localStorage.getItem('pizzaCoachIntroVist');
        ut.kjedeOmstartet = omstartet;
        ut.deigStaarEtterKjede = localStorage.getItem('pizzaAktivDeig')==='deig-42';
        // Uten flagg i svaret: ingenting skjer
        omstartet=false;
        localStorage.setItem('pizzaUser', JSON.stringify({id:'uX',name:'X'}));
        window.fetch=async(url,opts)=>({ok:true, json:async()=>({ok:true})});
        checkAuthOnLoad();
        await new Promise(r=>setTimeout(r,0)); await new Promise(r=>setTimeout(r,0));
        ut.stilleUtenFlagg = !!localStorage.getItem('pizzaUser') && !omstartet;
        return ut;
      } finally {
        window.fetch=ekteFetch; window.plasserOmstart=ekteOmstart;
        try{ localStorage.removeItem('pizzaAktivDeig'); localStorage.removeItem('pizzaCoachIntroVist'); localStorage.removeItem('pizzaLang'); }catch(e){}
        try{ if(_origUser===null) localStorage.removeItem('pizzaUser'); else localStorage.setItem('pizzaUser',_origUser); }catch(e){}
        const am=document.getElementById('admin-modal-body'); if(am) am.innerHTML='';
      }
    }""")
    ok183 = all(r183.values())
    results.append(('admin_first_time_flag_replays_first_run_without_touching_dough', ok183, r183))

    # v0.876: språket kommer FØRST i førstegangsløpet (meldt inn: coach-kortet
    # kom før språkvalget). Stripa vises øverst på påloggingsskjermen når
    # språk ikke er valgt, bytte midt i løpet rerendrer skjermen uten å miste
    # tastet navn, og PIN-steget rerendres riktig (ny bruker-varianten).
    r184 = page.evaluate("""() => {
      resetTestState();
      const ut={};
      let oL=null,oH=null,oU=null;
      try{ oL=localStorage.getItem('pizzaLang'); oH=localStorage.getItem('pizzaSpraakHilstSett'); oU=localStorage.getItem('pizzaUser'); }catch(e){}
      const oLangVar=window._lang;
      try{
        localStorage.removeItem('pizzaLang'); localStorage.removeItem('pizzaSpraakHilstSett'); localStorage.removeItem('pizzaUser');
        window._lang='no';
        checkAuthOnLoad();
        const strip=document.getElementById('auth-spraak').innerHTML;
        ut.stripeVises = strip.includes('velgSpraakAuth') && strip.includes('English');
        ut.navnSkjermBak = !!document.getElementById('auth-name');
        document.getElementById('auth-name').value='Bob';
        velgSpraakAuth('en');
        ut.engelskSkjerm = document.getElementById('auth-body').innerHTML.includes('What is your name?');
        ut.navnBeholdt = document.getElementById('auth-name').value==='Bob';
        ut.stripeBorte = document.getElementById('auth-spraak').innerHTML==='';
        ut.valgLagret = (()=>{ try{ return localStorage.getItem('pizzaLang')==='en'; }catch(e){ return false; } })();
        // PIN-steget: språkbytte der rerendrer med riktig ny/eksisterende-variant
        window._authName='Bob'; window._authIsNew=true;
        document.getElementById('auth-body').innerHTML=authPinScreenHTML('Bob', true);
        try{ localStorage.removeItem('pizzaLang'); localStorage.removeItem('pizzaSpraakHilstSett'); }catch(e){}
        velgSpraakAuth('no');
        ut.pinRerendret = document.getElementById('auth-body').innerHTML.includes('Lag en 4-sifret PIN-kode');
        return ut;
      } finally {
        try{
          if(oL===null) localStorage.removeItem('pizzaLang'); else localStorage.setItem('pizzaLang',oL);
          if(oH===null) localStorage.removeItem('pizzaSpraakHilstSett'); else localStorage.setItem('pizzaSpraakHilstSett',oH);
          if(oU===null) localStorage.removeItem('pizzaUser'); else localStorage.setItem('pizzaUser',oU);
        }catch(e){}
        window._lang=oLangVar; window._authName=null; window._authIsNew=false;
        const as=document.getElementById('auth-spraak'); if(as) as.innerHTML='';
        try{ checkAuthOnLoad(); }catch(e){}
      }
    }""")
    ok184 = all(r184.values())
    results.append(('language_choice_comes_first_in_the_first_run_flow', ok184, r184))

    # v0.877: coach-kortet skal ALDRI utebli i stillhet (meldt inn: «trykte
    # kryss for å stenge språkvalg, så kom ikke pizzacoach»). To fronter:
    # (a) authComplete viser kortet FØR favoritt-synken og wizarden — en feil
    # der skal ikke dra kortet med seg; (b) besvares språkstripa INNE i appen
    # (innlogget), følger kortet rett etter — med samme éngangslås.
    r185 = page.evaluate("""async () => {
      resetTestState();
      const ut={};
      let oU=null,oC=null; try{ oU=localStorage.getItem('pizzaUser'); oC=localStorage.getItem('pizzaCoachIntroVist'); }catch(e){}
      const ekteSync=window.syncFavoriteButton, ekteWiz=window.wizEnterSettingsTab, ekteFetch=window.fetch;
      const m=document.getElementById('coach-modal');
      try{
        // (a) kortet overlever at ALT etterpå feiler
        localStorage.removeItem('pizzaCoachIntroVist');
        window.fetch=async()=>({ok:true, json:async()=>({ok:true})});
        window.syncFavoriteButton=async()=>{ throw new Error('nede'); };
        window.wizEnterSettingsTab=()=>{ throw new Error('wizard-krasj'); };
        try{ await authComplete('uR','RobustRune'); }catch(e){} // et kast her er selve regresjonen
        ut.kortTrossFeil = m.style.display==='flex';
        closeCoachModal();
        // (b) språkstripe besvart inne i appen → kortet følger (innlogget, ikke sett)
        localStorage.setItem('pizzaUser', JSON.stringify({id:'uR',name:'RobustRune'}));
        localStorage.removeItem('pizzaCoachIntroVist');
        velgSpraakHilsen(null);
        ut.kortEtterStripe = m.style.display==='flex';
        closeCoachModal();
        // éngangslåsen holder: andre gang skjer ingenting
        velgSpraakHilsen(null);
        ut.ikkeIgjen = m.style.display==='none';
        // utlogget: stripa alene åpner ingenting (authComplete eier visningen)
        localStorage.removeItem('pizzaUser');
        localStorage.removeItem('pizzaCoachIntroVist');
        velgSpraakHilsen(null);
        ut.stilleUtlogget = m.style.display==='none';
        return ut;
      } finally {
        window.syncFavoriteButton=ekteSync; window.wizEnterSettingsTab=ekteWiz; window.fetch=ekteFetch;
        try{ closeCoachModal(); }catch(e){}
        try{ localStorage.removeItem('pizzaSpraakHilstSett'); }catch(e){}
        try{ if(oU===null) localStorage.removeItem('pizzaUser'); else localStorage.setItem('pizzaUser',oU); }catch(e){}
        try{ if(oC===null) localStorage.removeItem('pizzaCoachIntroVist'); else localStorage.setItem('pizzaCoachIntroVist',oC); }catch(e){}
      }
    }""")
    ok185 = all(r185.values())
    results.append(('coach_card_survives_startup_failures_and_follows_language_strip', ok185, r185))

    # v0.817: gjærens tilstand — aapnet toerrgjær mister styrke, og mengden
    # ganges opp (1/styrke) saa virkningen blir som fersk og hevetidene staar.
    # Bakgrunn: bakst 16.08 laa 20-30 % bak modellen tross varmt kjoekken;
    # aapnet boks var hovedmistenkt (F38). Fryser: fersk er identisk med foer
    # (0.75/1.5), «lenge» ganger opp alle metodene (ogsaa hurtig/kveld som
    # regner gjaeren i egne grener), hurtig-PROSAEN bruker samme tall som
    # recipeFor (hurtigSteps leser naa recipeFor — F17; en lokal duplikat
    # ville vaert to dommere), mania er unntatt (sitert kildeoppskrift), og
    # «egen 50 %» dobler.
    r175 = page.evaluate("""() => {
      resetTestState();
      const base=()=>{S.type='napoletana';S.mel=500;S.hydro=62;S.temp=22;S.gjaer='torr';
        S.kjokkenmaskin='ankarsrum';S.fridgeC=3;S.poolishAndel=0.5;S.poolishCold=false;
        S.poolishH=14;S.bigaH=18;S.cold=48;S.hurtigH=6;S.kveldH=10;S.gjaertest=false;};
      base(); S.gjaerTilstand='fersk'; S.gjaerStyrkePct=100;
      S.method='standard'; const stdFersk=recipeFor().yDry;
      S.method='hurtig'; const huFersk=recipeFor().yDry;
      S.gjaerTilstand='lenge';
      S.method='standard'; const stdLenge=recipeFor().yDry;
      S.method='kveld'; const kvFersk=(S.gjaerTilstand='fersk',recipeFor().yDry); S.gjaerTilstand='lenge';
      const kvLenge=recipeFor().yDry;
      S.method='hurtig'; const rec=recipeFor(); const huLenge=rec.yDry;
      const st1=hurtigSteps(new Date('2026-08-16T09:00:00')).steps;
      const prosaHarTall=st1[0].desc.includes(`${rec.yDry}g`);
      S.method='mania'; const mF=(S.gjaerTilstand='fersk',recipeFor().yDry); S.gjaerTilstand='lenge';
      const maniaLik=recipeFor().yDry===mF;
      S.method='standard'; S.gjaerTilstand='egen'; S.gjaerStyrkePct=50;
      const stdEgen=recipeFor().yDry;
      S.gjaerTilstand='fersk'; S.gjaerStyrkePct=100;
      return { stdFersk, huFersk, stdLenge, kvFersk, kvLenge, huLenge, prosaHarTall, maniaLik, stdEgen };
    }""")
    ok175 = (
      r175['stdFersk'] == 0.75 and r175['huFersk'] == 1.5 and
      r175['stdLenge'] == 1.08 and r175['huLenge'] == 2.14 and
      abs(r175['kvLenge'] - r175['kvFersk'] / 0.7) < 0.02 and
      r175['prosaHarTall'] and r175['maniaLik'] and
      r175['stdEgen'] == 1.51
    )
    results.append(('opened_yeast_scales_amount_everywhere_prose_agrees_mania_exempt', ok175, r175))

    # v0.818: hakene er innholdsnoeklet, saa en appoppdatering som omskrev et
    # TALL i et steg gjorde lagrede hak foreldreloese ved gjenaapning (meldt
    # inn etter baket 16.08, som spente over v0.810-0.817). Naa flyttes et hak
    # som ikke matcher eksakt, men hvis tittel matcher noeyaktig ETT steg —
    # gjort er gjort selv om tallene ble omformulert. Fryser regelen: flytting
    # ved unik tittel (steg + understeg), INGEN flytting ved tittelkollisjon
    # eller ukjent tittel, og live-oppfoerselen (r31c) er uroert siden
    # migreringen kun kalles fra openBake.
    r176 = page.evaluate("""() => {
      resetTestState();
      const ut={};
      window._steps=[{title:'A',desc:'1g',substeps:['x 1g']},{title:'A',desc:'2g'},{title:'B',desc:'3g'}];
      window._checked=new Set(['S|A|999','S|B|999']);
      window._checkedSubsteps=new Set(['B|A|0|999']);
      migrerHakVedApning();
      ut.kollisjonUrort=window._checked.has('S|A|999');
      ut.bFlyttet=window._checked.has(stepSig(window._steps[2]));
      ut.substepKollisjonUrort=window._checkedSubsteps.has('B|A|0|999');
      setLayout('mob');
      const cfg={type:'napoletana',method:'hurtig',hurtigH:6,mel:500,hydro:62,temp:22,gjaer:'torr',kjokkenmaskin:'ankarsrum',oven:'pizza',meltype:'doppio_zero'};
      Object.assign(S,cfg); S.mode='start'; S.gjaerTilstand='fersk'; S.gjaerStyrkePct=100;
      window._planChosen=true; window._activeAnchorISO=null;
      window._checked=new Set(); window._checkedSubsteps=new Set();
      mobShowTab('plan'); mobGen();
      const sig1=stepSig(window._steps[0]), sub1=substepSig(window._steps[0],0);
      const bake={id:'t9',name:'Test',status:'active',ownerId:currentUserId(),
                  config:{...cfg},anchorMode:'start',anchorISO:'2026-08-16T09:47:00',
                  checkedSteps:[sig1,'S|Finnes ikke|1'],checkedSubsteps:[sub1],checkedIngredients:[]};
      window._bakesCache=[bake];
      S.gjaerTilstand='lenge';
      openBake('t9');
      ut.stegOverlever=stepChecked(window._steps[0],0);
      ut.substepOverlever=window._checkedSubsteps.has(substepSig(window._steps[0],0));
      ut.ukjentTittelIkkeFlyttet=window._checked.has('S|Finnes ikke|1');
      closeActiveDeig(); S.gjaerTilstand='fersk'; S.gjaerStyrkePct=100; window._bakesCache=[];
      window._checked=new Set(); window._checkedSubsteps=new Set();
      return ut;
    }""")
    ok176 = all(r176.values())
    results.append(('reopened_dough_checkmarks_survive_recipe_rewording', ok176, r176))

    # v0.819: «Hvorfor gikk det feil?» under Mer — funnene fra baket 16.08 som
    # symptomordnet feilsoeking. Fryser: doer i Mer-fanen OG PC-menyen, modal
    # aapner/lukker, NOEYAKTIG 7 symptomer, noekkelinnhold paa begge spraak
    # (doerene til verktoeyene: Gjaerens tilstand, fingertesten, stekevinduet,
    # IR-maalingen), og at innholdet er statisk kvalitativt (ingen gramtall
    # fra en plan — ingen ny to-dommere-flate).
    r177 = page.evaluate("""() => {
      resetTestState();
      const ut={};
      window._lang='no'; openFeilsokModal();
      const m=document.getElementById('feilsok-modal');
      const h=document.getElementById('feilsok-body').innerHTML;
      ut.aapen=m&&m.style.display==='flex';
      ut.antallSymptomer=document.querySelectorAll('#feilsok-body .feilsok-sym').length;
      ut.harGjaerdoer=h.includes('Gjærens tilstand');
      ut.harFingertest=/[Ff]ingertest/.test(h);
      ut.harVindu=h.includes('vindu');
      ut.harIR=h.includes('IR-termometer');
      ut.ingenPlangram=!/\\d+g /.test(h.replace(/&nbsp;/g,' '));
      closeFeilsokModal();
      ut.lukket=m.style.display==='none';
      window._lang='en'; openFeilsokModal();
      ut.engelsk=document.getElementById('feilsok-body').innerHTML.includes('Yeast condition');
      closeFeilsokModal(); window._lang='no';
      ut.merRad=!!document.getElementById('mer-feilsok');
      ut.pcDoer=!!document.getElementById('pc-menu-feilsok');
      return ut;
    }""")
    ok177 = (
      r177['aapen'] and r177['antallSymptomer'] == 7 and
      r177['harGjaerdoer'] and r177['harFingertest'] and r177['harVindu'] and
      r177['harIR'] and r177['ingenPlangram'] and r177['lukket'] and
      r177['engelsk'] and r177['merRad'] and r177['pcDoer']
    )
    results.append(('why_did_it_go_wrong_lives_under_more_with_seven_symptoms', ok177, r177))

    # v0.820: Ferdige-kortet — tre knapper delte linje med teksten, og ved
    # stor skrift/smal skjerm ble tekstkolonnen saa smal at meta-linja sto med
    # ETT ord per linje mens knappene laa oppaa navnet (meldt inn med
    # skjermbilde, fs-large aktiv). Naa kan toppraden brytes (flex-wrap):
    # faar ikke knappene plass ved siden av, faller de ned paa egen linje og
    # teksten faar full bredde. Fryses med geometri: ingen knapp overlapper
    # navnet, og meta-linja faar minst 75 % av kortbredden ved 280px.
    # (Alle rect-maal skjer i samme zoom — fs-large skalerer alt likt.)
    r178 = page.evaluate("""() => {
      resetTestState();
      // v0.872: ferdig-kortet er kollapset som standard — geometrivakten
      // gjelder det ÅPNE kortet, så åpne det før målingen.
      window._openFerdige=new Set(['t1']);
      const prov=(bredde,status)=>{
        const bake={id:'t1',name:'Søndagspizza',status,favorite:false,
                    config:{type:'napoletana',method:'hurtig',hydro:62,cold:48},
                    anchorMode:'start',anchorISO:'2026-08-16T09:47:00',savedBy:'Rune',
                    finishedAt:'2026-08-17T08:44:00',rating:4,note:'Fulgte plan rimelig nøyaktig.'};
        const holder=document.createElement('div');
        holder.style.cssText=`position:fixed;top:0;left:0;width:${bredde}px;background:#fff;z-index:9999`;
        holder.innerHTML=bakeCardHTML(bake,true);
        document.body.appendChild(holder);
        const kort=holder.firstElementChild.getBoundingClientRect();
        const navnEl=[...holder.querySelectorAll('div')].find(x=>x.textContent.startsWith('Søndagspizza')&&x.style.fontWeight==='600');
        const meta=holder.querySelector('.admin-umeta').getBoundingClientRect();
        const knapper=[...holder.querySelectorAll('button')];
        const a=navnEl.getBoundingClientRect();
        let overlapp=false;
        knapper.forEach(k=>{const c=k.getBoundingClientRect();
          if(!(a.right<=c.left||c.right<=a.left||a.bottom<=c.top||c.bottom<=a.top)) overlapp=true;});
        holder.remove();
        return {overlapp, metaAndel:Math.round(meta.width/kort.width*100), knapper:knapper.length};
      };
      const ut={ ferdig:prov(280,'finished'), aktiv:prov(280,'active') };
      window._openFerdige=new Set();
      return ut;
    }""")
    ok178 = (
      r178['ferdig']['overlapp'] is False and r178['ferdig']['metaAndel'] >= 75 and
      r178['ferdig']['knapper'] >= 3 and
      r178['aktiv']['overlapp'] is False and r178['aktiv']['metaAndel'] >= 75
    )
    results.append(('finished_card_buttons_wrap_below_instead_of_squeezing_text', ok178, r178))

    # v0.822: kald bulk-variant av Langtidsdeig (Pizzamani-moensteret): 2t bulk
    # rom -> S.cold timer kaldt I BULK -> forme kald deig -> lang etterheving
    # (8t ved 22°) -> stek. Fryser: kjedens rekkefoelge og varigheter, tf-
    # skalering av begge romfasene (18° -> ×1,6), ankertreff i end-modus,
    # at Q10-integralet gir MINDRE gjaer enn emne-varianten (flere romtimer =
    # mer last -> mindre gjaer, helt uten egen kurve), at standardvarianten er
    # uendret, og at UI-bryteren kun vises for Langtidsdeig.
    r180 = page.evaluate("""() => {
      resetTestState();
      window._lang='no';
      S.type='napoletana'; S.method='standard'; S.mel=500; S.hydro=65; S.cold=48;
      S.temp=22; S.gjaer='torr'; S.kjokkenmaskin='ankarsrum'; S.fridgeC=3;
      S.gjaerTilstand='fersk'; S.mode='end'; S.gjaertest=false; S.sammaltPct=0;
      const anchor=new Date('2026-08-22T17:00:00');
      S.kaldBulk=false; const yStd=recipeFor().yDry; const stdN=stepsForAnchor(anchor).length;
      S.kaldBulk=true;  const yKB=recipeFor().yDry; const st=stepsForAnchor(anchor);
      const titler=st.map(x=>x.title);
      const dur=t=>{const x=st.find(s=>s.title.startsWith(t)); return x?x.dur:null;};
      const kjede=st.filter(s=>s.dispLoc!=='ovn'&&!s.title.includes('kickstart'));
      let mono=true;
      for(let i=0;i<kjede.length-1;i++){const e=new Date(kjede[i].at).getTime()+(kjede[i].dur||0)*60000;
        if(Math.abs(e-new Date(kjede[i+1].at).getTime())>60000) mono=false;}
      const siste=new Date(st[st.length-1].at);
      S.temp=18; const eh18=(stepsForAnchor(anchor).find(s=>s.title.startsWith('Etterheving'))||{}).dur;
      S.temp=22;
      setLayout('mob'); applyMobTypeUI();
      const wrap=document.getElementById('mob-kaldbulk-wrap');
      const uiStd=wrap&&wrap.style.display!=='none';
      S.method='poolish'; applyMobTypeUI();
      const uiPoolish=wrap.style.display!=='none';
      S.method='standard'; S.kaldBulk=false; applyMobTypeUI();
      return { rekkefoelge: titler.join('|'),
               bulk:dur('Bulk-heving'), kald:dur('Kjøleskapsheving'), eh:dur('Etterheving'),
               eh18, mono, anker: siste.getHours()===17&&siste.getMinutes()===0,
               yStd, yKB, stdN };
    }""")
    ok180 = (
      r180['rekkefoelge'] == 'Ankarsrum — bland og autolyse|Vekk gjæren (kickstart)|Tilsett gjær og salt — elt ferdig|Bulk-heving i romtemperatur|Kjøleskapsheving i bulk|Form emner (kald deig)|Etterheving (8 t)|Sett på ovnen 🔥|Strekk og stek 🔥' and
      r180['bulk'] == 120 and r180['kald'] == 2880 and r180['eh'] == 480 and
      r180['eh18'] == 768 and r180['mono'] and r180['anker'] and
      r180['yKB'] < r180['yStd'] and r180['yStd'] == 0.75 and r180['yKB'] == 0.53 and
      r180['stdN'] == 9 # v0.824: +kickstart
    )
    results.append(('cold_bulk_variant_chains_correctly_and_q10_adapts_yeast', ok180, r180))

    # v0.823: sammalt-innslag i melblandingen (Pizzamani-signaturen: ~10 % fin
    # sammalt rug/emmer). VISNINGSDELING av samme total: mel-raden viser
    # blandingen, stegprosaen beholder totalen (sann — du tilsetter
    # blandingen), grunnmelets vindu styrer planen. Fryser: 0 % identisk med
    # foer, delingen summerer til totalen, begge typene navngis, Mania er
    # unntatt, og typevelgeren vises kun naar et innslag er valgt.
    r181 = page.evaluate("""() => {
      resetTestState();
      window._lang='no';
      S.type='napoletana'; S.method='standard'; S.mel=500;
      const rad=()=>baseIngredientRows({mel:S.mel,vann:325,hydro:65,salt:14,gjaer:'1g'})[0].v;
      S.sammaltPct=0; const r0=rad();
      S.sammaltPct=10; S.sammaltType='rug'; const r10=rad();
      S.sammaltPct=15; S.sammaltType='emmer'; const r15=rad();
      const sp=sammaltSplitt(500);
      S.method='mania'; const rM=rad(); S.method='standard';
      setLayout('mob'); applyMobTypeUI();
      const typeSynlig=document.getElementById('mob-gsamt-row').style.display!=='none';
      S.sammaltPct=0; renderSammaltUI();
      const typeSkjult0=document.getElementById('mob-gsamt-row').style.display==='none';
      S.method='mania'; renderSammaltUI();
      const skjultMania=document.getElementById('mob-sammalt-wrap').style.display==='none';
      S.method='standard'; S.sammaltPct=0; renderSammaltUI();
      return { r0, r10, r15, rM, sum: sp?sp.basis+sp.sam:null,
               typeSynlig, typeSkjult0, skjultMania };
    }""")
    ok181 = (
      r181['r0'] == '500g' and r181['r10'] == '450g + 50g sammalt rug' and
      r181['r15'] == '425g + 75g sammalt emmer' and r181['rM'] == '500g' and
      r181['sum'] == 500 and r181['typeSynlig'] and r181['typeSkjult0'] and
      r181['skjultMania']
    )
    results.append(('wholemeal_share_splits_the_flour_row_and_spares_mania', ok181, r181))

    # v0.823 (METHODS-opprydding): metodenavnene hadde fem lokale kopier
    # (metodekort, hvorfor-kart, statuslinje-kart x2, gjaertest-ternaer,
    # Smart-plan-etiketter) — registeret fantes (F21), men doemte ikke alene,
    # og hver variant maatte dryppes inn i hver kopi for haand. Naa leser alle
    # mN()/mNVariant() fra METHODS. Fryses med selve poenget som test: ENDRES
    # registeret, foelger alle flatene med — og variantnavnene (kald bulk,
    # kjoeleskaps-poolish) kommer fra samme dommer.
    r182 = page.evaluate("""() => {
      resetTestState();
      window._lang='no';
      const ut={};
      const orig=METHODS.standard.no;
      S.method='standard'; S.kaldBulk=false; S.poolishCold=false;
      window._planChosen=true;
      const bar=()=>deigStatusBarHTML(stepsForAnchor(new Date('2026-08-22T17:00:00')),true);
      // v0.833: baseline leses fra registeret (orig), ikke fra en literal —
      // testens poeng er at flatene FOELGER registeret, og det bevises av
      // «Testnavn»-runden under. Selve navnet eies av mnNo/mnEn (r-METHODS).
      ut.barNavn=bar().includes(orig);
      setLayout('mob'); mobMethodCards();
      ut.kortNavn=document.getElementById('mob-gmet').textContent.includes(orig);
      S.kaldBulk=true; ut.barVariant=bar().includes(orig+' (kald bulk)'); S.kaldBulk=false;
      S.method='poolish'; S.poolishCold=true;
      ut.barPoolishVariant=bar().includes('Poolish (kjøleskap)');
      S.poolishCold=false; S.method='standard';
      METHODS.standard.no='Testnavn';
      const fulgteBar=bar().includes('Testnavn');
      mobMethodCards();
      const fulgteKort=document.getElementById('mob-gmet').textContent.includes('Testnavn');
      METHODS.standard.no=orig;
      mobMethodCards();
      ut.enKilde=fulgteBar&&fulgteKort;
      window._lang='en'; ut.engelsk=mNVariant('hurtig')==='Quick dough'; window._lang='no';
      return ut;
    }""")
    ok182 = all(r182.values())
    results.append(('method_names_have_one_judge_the_methods_register', ok182, r182))

    # v0.824: kickstarten (vekk gjaeren i avholdt vann + honning) utvidet til
    # Langtidsdeig og Kveldsdeig — doed gjaer skal avsloeres FOER melet er
    # brukt, og investeringen er stoerst for de lange metodene. Langtidsdeig:
    # kicksteget goeres MENS autolysen hviler (starter +20 min, koster null
    # ekstra tid); Kveldsdeig: foerst i kjeden (+5 min total). Varmeregnskapet
    # (v0.812-moensteret) baerer begge: deigKomponenter faar kick-ledd paa
    # 41,5° ogsaa for standard/kveld. Fordeigsmetodene fikk i stedet
    # «kvitteringen»-setningen — fordeigen ER gjaertesten. Ett delt
    # kickstartSteg for alle tre metodene (tre kopier ville drevet).
    r183 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      const base=()=>{S.type='napoletana';S.mel=500;S.hydro=65;S.cold=48;S.temp=22;S.gjaer='torr';
        S.kjokkenmaskin='ankarsrum';S.fridgeC=3;S.gjaerTilstand='fersk';S.mode='start';S.gjaertest=false;
        S.sammaltPct=0;S.kaldBulk=false;S.poolishCold=false;S.poolishH=14;S.bigaH=18;S.kveldH=10;};
      const anchor=new Date('2026-08-20T10:00:00');
      base(); S.method='standard';
      const st=stepsForAnchor(anchor);
      ut.stdKickPos=(new Date(st[1].at)-new Date(st[0].at))/60000===20&&st[1].dur===5&&st[1].title==='Vekk gjæren (kickstart)';
      ut.stdSteg2=st[2].desc.includes('gjærblandingen fra kickstarten');
      const k=deigKomponenter(10);
      ut.stdVarmeLedd=k.length===3&&k[1][2]===41.5;
      S.method='kveld';
      const kk=deigKomponenter(10);
      ut.kveldVarmeLedd=kk.length===3&&kk[1][2]===41.5;
      const kst=stepsForAnchor(anchor);
      ut.kveldKickFoerst=kst[0].title==='Vekk gjæren (kickstart)'&&(new Date(kst[1].at)-new Date(kst[0].at))/60000===5;
      S.mode='end'; const ke=stepsForAnchor(anchor);
      const sk=new Date(ke[ke.length-1].at);
      ut.kveldAnker=sk.getHours()===10&&sk.getMinutes()===0;
      S.mode='start';
      S.method='poolish';
      ut.poolishKvitt=stepsForAnchor(anchor).some(s=>String(s.tip||'').includes('kvitteringen'));
      S.method='biga';
      ut.bigaKvitt=stepsForAnchor(anchor).some(s=>String(s.tip||'').includes('kvitteringen'));
      // poolish/biga har fordeig-ledd (4), IKKE kick-ledd
      ut.poolishUtenKick=deigKomponenter(10).length===4;
      base();
      return ut;
    }""")
    ok183 = all(r183.values())
    results.append(('kickstart_extends_to_direct_doughs_with_heat_booked', ok183, r183))

    # v0.825 (F36): ETTER oppstart (>=1 steg avhaket) slutter -/+ aa flytte
    # planen stille — de aapner en aerlig dialog: fortiden ligger fast, siste
    # passive fase kortes/forlenges, og vindusdommen felles mot melets
    # gjaeringsvindu. «Flytt likevel» utfoerer; «Avbryt» roerer ingenting.
    # FOER oppstart er alt som i v0.813 (r172 vokter den siden).
    r184 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      setLayout('mob');
      S.type='napoletana'; S.method='hurtig'; S.hurtigH=8; S.mel=500; S.hydro=62;
      S.temp=22; S.gjaer='torr'; S.mode='end'; S.meltype='doppio_zero';
      S.gjaerTilstand='fersk'; S.sammaltPct=0;
      document.getElementById('mob-ed').value='2026-08-20';
      document.getElementById('mob-et').value='18:00';
      window._planChosen=true; window._checked=new Set();
      mobShowTab('plan'); mobGen();
      skyvAnker(-15);
      ut.foerStart=document.getElementById('mob-et').value==='17:45';
      utfoerSkyv(15);
      window._checked=new Set([stepSig(window._steps[0])]);
      const feltFoer=document.getElementById('mob-et').value;
      skyvAnker(-15);
      const modal=document.getElementById('skyv-modal');
      ut.dialogAapnet=modal.style.display==='flex';
      ut.feltUrort=document.getElementById('mob-et').value===feltFoer;
      const h=document.getElementById('skyv-body').innerHTML;
      ut.viserFase=/Etterheving/.test(h)&&/korter/.test(h);
      ut.viserDom=/Innenfor vinduet/.test(h);
      closeSkyvModal(); utfoerSkyv(-15);
      ut.flyttet=document.getElementById('mob-et').value==='17:45';
      openSkyvModal(-240);
      ut.utenforDom=/Utenfor vinduet/.test(document.getElementById('skyv-body').innerHTML);
      closeSkyvModal();
      utfoerSkyv(15); window._checked=new Set();
      return ut;
    }""")
    ok184 = all(r184.values())
    results.append(('after_start_shift_asks_honestly_and_judges_the_window', ok184, r184))

    # v0.826 (F37): planen FOELGER avhakingen. Meldt inn fra et ekte bak:
    # brukeren begynte ~20 min foer planlagt oppstart, og planen pekte paa det
    # gamle klokkeslettet mens virkeligheten var i gang. Et hak som settes PAA
    # langt fra planlagt tid aapner naa «Gjorde du dette naa?» — ja flytter
    # hele planen (ren forskyvning, varigheter uendret, derfor ingen
    # vindusdom), nei lar den staa og demper spoersmaalet i to minutter
    # (bokfoeringsrunder skal ikke maase). Terskel ±5 min; siste steg og
    # flytende «starter naa»-planer (uten lagret anker) tilbys aldri.
    # NB: testen bruker EKTE naatid (Date.now inngaar i kontrakten som
    # testes) — ankeret settes derfor RELATIVT: grovt anker, les steg 0,
    # juster til steg0 = naa + oensket avvik. Toleranser (25-35 min) daekker
    # 5-minuttersavrundingen av skyvet.
    r185 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      setLayout('mob');
      S.type='napoletana'; S.method='hurtig'; S.hurtigH=8; S.mel=500; S.hydro=62;
      S.temp=22; S.gjaer='torr'; S.mode='end'; S.meltype='doppio_zero';
      S.gjaerTilstand='fersk'; S.sammaltPct=0;
      window._planChosen=true; window._checked=new Set(); window._foelgTausTil=0;
      mobShowTab('plan');
      // Tidligere tester i full kjoering kaller toggleStepDone med ankre
      // langt fra sanntid — det aapner (helt riktig) F37-dialogen der, og
      // den staar igjen aapen. Denne testen maa starte fra lukket dialog.
      closeFoelgModal();
      const modal=document.getElementById('foelg-modal');
      const settAnkerSlikAtSteg0Blir=(minFraNaa)=>{
        document.getElementById('mob-ed').value='2026-08-25';
        document.getElementById('mob-et').value='18:00';
        mobGen();
        const plan0=new Date(window._steps[0].at);
        const maal=new Date(Date.now()+minFraNaa*60000);
        const nyAnk=new Date(new Date('2026-08-25T18:00').getTime()+(maal-plan0));
        document.getElementById('mob-ed').value=fd(nyAnk);
        document.getElementById('mob-et').value=fT(nyAnk);
        mobGen();
      };
      // 4 min avvik: avrundes til et 5-minutters skyv, saa det er TERSKELEN
      // (±5 er stoey) som baerer denne — 2 min ville ogsaa vaert stanset av
      // avrundingen alene, og fanger ikke en fjernet terskel.
      settAnkerSlikAtSteg0Blir(4);
      toggleStepDone(0);
      ut.naerPlanIngenDialog = modal.style.display!=='flex' && window._checked.size===1;
      window._checked=new Set(); mobGen();
      settAnkerSlikAtSteg0Blir(30);
      const feltFoer=document.getElementById('mob-et').value;
      toggleStepDone(0);
      const h1=document.getElementById('foelg-body').innerHTML;
      ut.dialogVedAvvik = modal.style.display==='flex';
      ut.retningFoer = /før planen/.test(h1) && /tidligere/.test(h1);
      ut.feltUrort = document.getElementById('mob-et').value===feltFoer;
      document.getElementById('foelg-body').querySelectorAll('button')[1].click();
      ut.neiLukker = modal.style.display!=='flex';
      window._checked=new Set(); mobGen();
      toggleStepDone(0);
      ut.neiDemper = modal.style.display!=='flex';
      window._checked=new Set(); window._foelgTausTil=0; mobGen();
      toggleStepDone(0);
      const foerAnk=new Date(document.getElementById('mob-ed').value+'T'+document.getElementById('mob-et').value);
      document.getElementById('foelg-body').querySelectorAll('button')[0].click();
      const etterAnk=new Date(document.getElementById('mob-ed').value+'T'+document.getElementById('mob-et').value);
      const flyttMin=Math.round((etterAnk-foerAnk)/60000);
      ut.jaFlytter = modal.style.display!=='flex' && flyttMin<=-25 && flyttMin>=-35;
      const nyRaa=Math.abs(Date.now()-new Date(window._steps[0].at).getTime())/60000;
      ut.steg0NaaEtterFlytt = nyRaa<=6;
      window._checked=new Set(); window._foelgTausTil=0; mobGen();
      settAnkerSlikAtSteg0Blir(30);
      toggleStepDone(window._steps.length-1);
      ut.sisteStegIngenDialog = modal.style.display!=='flex';
      window._checked=new Set(); window._foelgTausTil=0;
      S.mode='start';
      window._activeAnchorISO=new Date(Date.now()-30*60000).toISOString();
      mobGen();
      toggleStepDone(0);
      const h2=document.getElementById('foelg-body').innerHTML;
      ut.startDialog = modal.style.display==='flex' && /etter planen/.test(h2) && /senere/.test(h2);
      const isoFoer=window._activeAnchorISO;
      document.getElementById('foelg-body').querySelectorAll('button')[0].click();
      const isoFlytt=Math.round((new Date(window._activeAnchorISO)-new Date(isoFoer))/60000);
      ut.startAnkerFlyttet = isoFlytt>=25 && isoFlytt<=35;
      window._checked=new Set(); window._foelgTausTil=0; window._activeAnchorISO=null;
      S.mode='start'; mobGen();
      toggleStepDone(1);
      ut.flytendeIngenDialog = modal.style.display!=='flex';
      window._checked=new Set(); S.mode='end';
      return ut;
    }""")
    ok185 = all(r185.values())
    results.append(('checked_step_offers_to_reanchor_the_plan', ok185, r185))

    # v0.829: bulkhvile i Kveldsdeig (alternativ A, valgt av Rune). Meldt inn
    # via ekstern gjennomgang: deigen gikk fra eltekrok via runding rett i
    # kulda uten ett varmt minutt som samlet deig. Naa: passivt 40-minutters
    # «Hvile i bollen» mellom elting og forming, PAA som standard
    # (S.kveldHvile i DEF → lagres med deigen), toknapps-velger i metodevalget
    # (kaldBulk-moensteret), og «rekker ikke»-varselet tilbyr aa droppe hvilen
    # med ett trykk — men BARE naar det faktisk redder steketiden (<=42 min
    # for sent). Kjeden avhenger kun av S, aldri av veggklokka (bevisst valg
    # mot alternativ B — en klokkestyrt kjede ville restrukturert planen
    # midt i baket). Memo-noekkelen i currentFermentLoad maa kjenne bryteren
    # (v0.822-laerdommen).
    r186 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      setLayout('mob');
      S.type='napoletana'; S.method='kveld'; S.kveldH=10; S.mel=500; S.hydro=65;
      S.temp=22; S.fridgeC=3; S.gjaer='torr'; S.mode='start';
      window._planChosen=true; window._checked=new Set();
      ut.standardPaa = DEF.kveldHvile===true && SETUP_FIELDS.includes('kveldHvile');
      const a=new Date('2026-08-25T21:30:00');
      const med=kveldSteps(a).steps;
      const hvIdx=med.findIndex(s=>s.title==='Hvile i bollen');
      ut.hvilePlassert = med.length===8 && hvIdx===2 && med[hvIdx].passive===true
        && med[hvIdx].dur===40 && med[1].title.includes('bland deig')
        && med[3].title==='Form emner → kjøleskap';
      S.kveldHvile=false;
      const uten=kveldSteps(a).steps;
      ut.utenHvile = uten.length===7 && !uten.some(s=>s.title==='Hvile i bollen');
      ut.skyver40 = (new Date(med[med.length-1].at)-new Date(uten[uten.length-1].at))/60000===40;
      S.kveldHvile=true;
      const l1=currentFermentLoad(); S.kveldHvile=false; const l2=currentFermentLoad(); S.kveldHvile=true;
      ut.lastSkiller = l1!==null && l2!==null && l1!==l2;
      mobShowTab('settings'); applyMobTypeUI();
      ut.velgerSynlig = document.getElementById('mob-ksub').style.display!=='none'
        && document.getElementById('mob-kh-med-btn').textContent.includes('40');
      setKveldHvile(false);
      ut.velgerVirker = S.kveldHvile===false;
      setKveldHvile(true);
      // «rekker ikke»-varselet: steketid satt saa oppstarten er ~20 min i
      // fortiden — dropp-knappen skal vises, og et klikk skal redde planen.
      S.mode='end'; mobShowTab('plan');
      const tot=5+15+40+15+10*60+90;
      const sett=(minSlakk)=>{
        const bake=new Date(Date.now()+(tot+minSlakk)*60000);
        document.getElementById('mob-ed').value=fd(bake);
        document.getElementById('mob-et').value=fT(bake);
        mobGen();
        return document.getElementById('mob-plan-content').innerHTML;
      };
      const h1=sett(-20);
      ut.varselMedDropp = /Oppstarten har allerede passert/.test(h1) && /Dropp hvilen \\(40 min\\)/.test(h1);
      setKveldHvile(false);
      const h2=document.getElementById('mob-plan-content').innerHTML;
      ut.droppRedder = S.kveldHvile===false && !/Oppstarten har allerede passert/.test(h2);
      setKveldHvile(true);
      const h3=sett(-70);
      ut.forSentIngenDropp = /Oppstarten har allerede passert/.test(h3) && !/Dropp hvilen/.test(h3);
      S.mode='start'; S.kveldHvile=true; mobGen();
      return ut;
    }""")
    ok186 = all(r186.values())
    results.append(('evening_dough_bulk_rest_default_on_with_honest_escape', ok186, r186))

    # v0.830: hvert Smart-plan-kort viser SIN planlagte oppstart («🚀 Begynn …»)
    # — foer sto oppstarten kun i vinner-sammendraget, og alternativkortene
    # sa bare varighet («~27t»), som ikke er beslutningen. Kilden er
    # kandidatens startIso (foerste aktive steg, timesOf) — samme kjede som
    # «Aapne planen» lander paa. fBegynn sier naere tidspunkt menneskelig:
    # «i dag»/«i kveld» (fra 17), «i morgen», ellers full dato (fDT).
    # fBegynn-delene er relative til ekte naa — det ER kontrakten.
    r187 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      const now=new Date();
      ut.iDag=/^(i dag|i kveld) \\d\\d:\\d\\d$/.test(fBegynn(new Date(now)));
      ut.iMorgen=fBegynn(new Date(now.getTime()+864e5)).startsWith('i morgen ');
      ut.fjern=/kl\\. \\d\\d:\\d\\d$/.test(fBegynn(new Date(now.getTime()+7*864e5)));
      const savedSched=window._pizzatidSchedule;
      window._pizzatidSchedule=defaultPizzatidSchedule();
      S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.gjaer='torr';
      S.kjokkenmaskin='ankarsrum'; S.oven='pizza';
      let a=new Date(2027,7,1,18,0); while(a.getDay()!==5) a.setDate(a.getDate()+1);
      const d=document.createElement('div'); d.id='__t187'; document.body.appendChild(d);
      renderResultBlock('__t187','fre 18:00', a.toISOString());
      const h=d.innerHTML; d.remove();
      window._pizzatidSchedule=savedSched;
      const reg=window._betaResultRegistry[window._betaResultRegistry.length-1];
      const kort=betaKortUtvalg(reg.results);
      const deler=h.split('class="beta-card');
      ut.flereKort=kort.length>=2;
      let alleViser=true, riktigPerKort=true;
      kort.forEach((c,i)=>{
        const kh=deler[i+1]||'';
        if(!/🚀 Begynn/.test(kh)) alleViser=false;
        if(!kh.includes(escH(fBegynn(new Date(c.startIso))))) riktigPerKort=false;
      });
      ut.alleViser=alleViser;
      ut.riktigPerKort=riktigPerKort;
      return ut;
    }""")
    ok187 = all(r187.values())
    results.append(('smart_plan_cards_show_their_own_start_time', ok187, r187))

    # v0.831: «Start ny deig» fra flere steder — Mer-fanen, PC-menyen,
    # «Fortsetter»-baren og etter «Merk ferdig» (🎉-varianten). Alle gaar
    # gjennom EN inngang (startNyDeigForespoersel) som gjenbruker doReset().
    # Vern KUN naar noe kan mistes (aapen navngitt deig eller avhakede steg);
    # et blankt oppsett nullstilles uten spoersmaal. Avbryt roerer ingenting;
    # Ja nullstiller alt. Dialogen minner om at deigen er trygt lagret under
    # Deiger naar den har navn.
    r188 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      setLayout('mob'); window._planChosen=true;
      const modal=document.getElementById('startny-modal');
      closeStartNyModal();
      const merEl=document.getElementById('mer-startny');
      ut.merRad = !!merEl && merEl.textContent.includes('Start ny deig')
        && ((merEl.closest('.mob-setting-row')||{}).getAttribute('onclick')||'').includes('startNyDeigForespoersel');
      ut.pcRad = ((document.getElementById('pc-menu-startny')||{getAttribute:()=>''}).getAttribute('onclick')||'').includes('startNyDeigForespoersel');
      window._activeDeigId='t1'; window._activeDeigName='Testdeig';
      const bar=activeDeigIndicatorHTML();
      ut.barKnapp = bar.includes('startNyDeigForespoersel') && bar.includes('Start ny');
      window._activeDeigId=null; window._activeDeigName=null;
      window._checked=new Set(); window._checkedSubsteps=new Set(); window._checkedIngredients=new Set();
      S.mel=800;
      startNyDeigForespoersel();
      ut.direkteReset = modal.style.display!=='flex' && S.mel===DEF.mel;
      S.mel=800; window._checked=new Set(['S|x|1']);
      startNyDeigForespoersel();
      ut.vernVises = modal.style.display==='flex' && S.mel===800 && window._checked.size===1;
      const knapper=()=>document.getElementById('startny-body').querySelectorAll('button');
      knapper()[1].click();
      ut.avbrytBevarer = modal.style.display!=='flex' && S.mel===800 && window._checked.size===1;
      window._activeDeigId='t2'; window._activeDeigName='Søndagspizza';
      startNyDeigForespoersel();
      const h=document.getElementById('startny-body').innerHTML;
      ut.vernNavn = /Søndagspizza/.test(h) && /Deiger/.test(h);
      knapper()[0].click();
      ut.jaNullstiller = modal.style.display!=='flex' && S.mel===DEF.mel
        && window._checked.size===0 && window._activeDeigId===null;
      window._activeDeigId='t3'; window._activeDeigName='X'; window._checked=new Set();
      openStartNyModal(true);
      ut.feirer = document.getElementById('startny-modal-tittel').textContent.includes('🎉');
      closeStartNyModal();
      window._activeDeigId=null; window._activeDeigName=null;
      ut.ferdigKobling = confirmFinishBake.toString().includes('startNyDeigForespoersel(true)');
      window._planChosen=true;
      return ut;
    }""")
    ok188 = all(r188.values())
    results.append(('start_fresh_reachable_from_many_places_with_guard', ok188, r188))

    # v0.821 (skisse C): innloggingen leder med LOEFTET, ikke navnet —
    # killer-funksjonen i en setning («Si naar du vil spise. Appen finner ut
    # resten.») som overskrift, appnavnet som liten etikett over. Fryser begge
    # spraak (i18n via st/syncI18nUI) og at etiketten fortsatt finnes.
    r179 = page.evaluate("""() => {
      resetTestState();
      const ov=document.getElementById('auth-overlay');
      window._lang='no'; try{syncI18nUI();}catch(e){}
      const ut={
        tag1:document.getElementById('auth-tag1').textContent,
        tag2:document.getElementById('auth-tag2').textContent,
        etikett:ov.textContent.includes('UltimatePizza')
      };
      window._lang='en'; try{syncI18nUI();}catch(e){}
      ut.tag1en=document.getElementById('auth-tag1').textContent;
      ut.tag2en=document.getElementById('auth-tag2').textContent;
      window._lang='no'; try{syncI18nUI();}catch(e){}
      return ut;
    }""")
    ok179 = (
      r179['tag1'] == 'Si når du vil spise.' and
      r179['tag2'] == 'Appen finner ut resten.' and
      r179['etikett'] and
      r179['tag1en'] == 'Say when you want to eat.' and
      r179['tag2en'] == 'The app works out the rest.'
    )
    results.append(('login_leads_with_the_promise_in_both_languages', ok179, r179))

    # v0.834: to ting som henger sammen.
    # (A) Kjoleskaps-tipset ga EN diagnose (kaldt skap) og EN utvei (mer tid) -
    #     en lapp for denne baksten, ikke en fiks. Verre: det lot spoersmaalet
    #     "er gjaeren doed?" staa aapent, og det er den dyreste feiltolkningen
    #     naar emnet ligger stille - da helles det i mer gjaer, eller deigen
    #     kastes. Etter v0.824 ER svaret gitt FOER kjoleskapet: direktedeigene
    #     har kickstarten, fordeigsmetodene har boblene i fordeigen. Tipset sier
    #     det naa rett ut, og navngir riktig kvittering per metode.
    # (B) Utveien som varer er kjoleskapstemperaturen (F13) - og den fantes bare
    #     paa mobil. Stegtekstene er ordrett like i begge layouter
    #     (1:1-invarianten), saa et raad om en kontroll PC ikke har er en
    #     blindvei for halve brukerne. Kontrollen er lagt til paa PC, og da
    #     maatte pgrp laere aa lagre TALL: data-attributter er alltid strenger,
    #     og '5' i S.fridgeC foelger med inn i bakeloggen og inn i motorens
    #     interpolasjon. DEF er typefasiten.
    r180 = page.evaluate("""() => {
      const sv={lang:window._lang, method:S.method, type:S.type, fridgeC:S.fridgeC};
      window._lang='no';
      const ut={kilde:{}, utvei:{}, absolverer:{}};
      for(const m of ['standard','kveld','poolish','biga']){
        S.method=m;
        const t=TIP.coldRise;
        ut.kilde[m]=t.includes('viste seg i live i kickstarten')?'kickstart'
                   :t.includes('viste seg i live i fordeigen')?'fordeig':'MANGLER';
        ut.utvei[m]=t.includes('Kjøleskapstemperatur');
        ut.absolverer[m]=t.includes('gjæren er ikke synderen');
      }
      // 1:1: nøyaktig samme stegtekst i begge layouter
      S.method='standard';
      setLayout('pc');  const pcTxt=TIP.coldRise;
      setLayout('mob'); const mobTxt=TIP.coldRise;
      setLayout('pc');
      ut.likTekst = (pcTxt===mobTxt);
      // PC-kontrollen finnes, og et klikk lagrer TALL - ikke '5'
      ut.finnes = !!document.getElementById('gfridge');
      document.querySelector('#gfridge .pill[data-v="5"]').click();
      ut.verdi=S.fridgeC; ut.type=typeof S.fridgeC;
      // ... og et strengfelt skal fortsatt bli streng
      document.querySelector('#ggj .pill[data-v="fersk"]').click();
      ut.strengFeltType=typeof S.gjaer;
      S.gjaer=sv.gjaer||'torr'; pgrp('ggj','gjaer');
      // Synligheten foelger METHODS.fridgeTemp, som paa mobil
      ut.synlig={};
      for(const m of ['standard','poolish','kveld','mania','hurtig']){
        S.method=m; S.type='napoletana'; applyTypeUI();
        ut.synlig[m]=(document.getElementById('gfridge-wrap').style.display!=='none');
      }
      S.type='ingenelting'; S.method='standard'; applyTypeUI();
      ut.synlig['ingenelting']=(document.getElementById('gfridge-wrap').style.display!=='none');
      window._lang=sv.lang; S.method=sv.method; S.type=sv.type; S.fridgeC=sv.fridgeC;
      pgrp('gfridge','fridgeC'); applyTypeUI(); try{syncI18nUI();}catch(e){}
      return ut;
    }""")
    ok180 = (
      r180['kilde'] == {'standard':'kickstart','kveld':'kickstart',
                        'poolish':'fordeig','biga':'fordeig'}
      and all(r180['utvei'].values()) and all(r180['absolverer'].values())
      and r180['likTekst'] and r180['finnes']
      and r180['verdi'] == 5 and r180['type'] == 'number'
      and r180['strengFeltType'] == 'string'
      and r180['synlig'] == {'standard':True,'poolish':True,'kveld':True,
                             'mania':False,'hurtig':False,'ingenelting':False}
    )
    results.append(('cold_rise_clears_the_yeast_and_its_fix_reaches_both_layouts', ok180, r180))

    # v0.835: kontrast-invarianten. To reelle bugs i denne klassen naadde prod
    # uten at noen av testene KUNNE se dem, fordi ingen test leser beregnede
    # stiler: v0.802 (nesten hvit tekst paa lys pergament i Pizzatype/Meny/
    # Avanserte innstillinger — 1,07:1) og v0.834 (valgt segment hvit-paa-hvit).
    # Skjermbilde-diffing ville vaert flaky og bredt; dette maaler i stedet
    # WCAG-kontrasten (tekstfarge mot foerste dekkende bakgrunn oppover i
    # treet) for et fast sett noekkelementer i BEGGE layouter.
    # Grensa er 3,0:1 — WCAG-kravet for UI-komponenter/stor tekst. Maalt i dag
    # (v0.835): laveste reelle verdi er 3,58 (hvit paa aksent-oransje, et
    # bevisst merkevalg); feilklassen ligger paa ~1,0–1,5. Grensa skiller altsaa
    # bug fra tonevalg med god margin til begge sider.
    r181 = page.evaluate("""() => {
      const lum=(r,g,b)=>{const f=v=>{v/=255;return v<=0.04045?v/12.92:Math.pow((v+0.055)/1.055,2.4)};return 0.2126*f(r)+0.7152*f(g)+0.0722*f(b)};
      const parse=c=>{const m=c.match(/rgba?\\(([\\d.]+),\\s*([\\d.]+),\\s*([\\d.]+)(?:,\\s*([\\d.]+))?\\)/);return m?{r:+m[1],g:+m[2],b:+m[3],a:m[4]===undefined?1:+m[4]}:null};
      const bgFor=el=>{let e=el;while(e&&e!==document.documentElement){const c=parse(getComputedStyle(e).backgroundColor);if(c&&c.a>=0.99)return c;e=e.parentElement}const c=parse(getComputedStyle(document.body).backgroundColor);return (c&&c.a>=0.99)?c:{r:255,g:255,b:255,a:1}};
      const ratio=el=>{const fg=parse(getComputedStyle(el).color),bg=bgFor(el);if(!fg)return null;const l1=lum(fg.r,fg.g,fg.b),l2=lum(bg.r,bg.g,bg.b);return (Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05)};
      const KRAV=3.0;
      const sjekk=(navn,selektor,daarlige)=>{
        const el=document.querySelector(selektor);
        if(!el){ daarlige.push(navn+': MANGLER'); return; }
        const r=ratio(el);
        if(r===null||r<KRAV) daarlige.push(navn+': '+(r===null?'uleselig farge':r.toFixed(2)));
      };
      const varMob=document.getElementById('mob-layout').classList.contains('active');
      // Transitions AV under målingen: .pill m.fl. har transition på background,
      // og getComputedStyle midt i et tema-/tilstandsbytte leser da overgangens
      // STARTVERDI — målt: lys bakgrunn + mørk tekst i samme avlesning (1,05:1),
      // avhengig av hva testene foran tilfeldigvis hadde malt. Fargene som
      // testes er sluttilstandene; animasjonen dit er ikke testens tema.
      const stopp=document.createElement('style');
      stopp.textContent='*{transition:none!important;animation:none!important}';
      document.head.appendChild(stopp);
      const daarlige=[];
      const PC_SETT=[
        ['pc pill','#gtype .pill:not(.on)'], ['pc pill valgt','#gtype .pill.on'],
        ['pc meny','.menu-trigger'], ['pc avansert','.adv-toggle'],
        ['pc etikett','.sb .lbl'],
        ['pc segment valgt','#ggj .pill.on'], ['pc segment','#ggj .pill:not(.on)'],
        ['pc metodekort','#gmet .mc:not(.on) .mc-t'], ['pc metodekort valgt','#gmet .mc.on .mc-t'],
        ['pc nedtrekk','.dropdown-select select'], ['pc smart-cta','#pc-smart-cta-h'],
      ];
      setLayout('pc');
      for(const [navn,sel] of PC_SETT) sjekk(navn,sel,daarlige);
      // F12 (v0.847): samme sett i MØRK PC — temaet aktiveres bare ved
      // eksplisitt valg, så testen setter kvitteringen og rydder etter seg.
      const temaFoer=window._theme, kvittFoer=(()=>{try{return localStorage.getItem('pizzaThemeValgt')}catch(e){return null}})();
      setTheme('dark', true);
      for(const [navn,sel] of PC_SETT) sjekk('mørk '+navn,sel,daarlige);
      try{ if(kvittFoer===null) localStorage.removeItem('pizzaThemeValgt'); }catch(e){}
      setTheme(temaFoer||'dark');
      stopp.remove();
      setLayout('mob');
      for(const [navn,sel] of [
        ['mob fane','.mob-tab:not(.on)'], ['mob fane valgt','.mob-tab.on'],
        ['mob seksjonsetikett','.mob-section-lbl'], ['mob wizard-etikett','.wiz-qlbl'],
        ['mob pill','#mob-gtype .pill:not(.on)'], ['mob pill valgt','#mob-gtype .pill.on'],
      ]) sjekk(navn,sel,daarlige);
      setLayout(varMob?'mob':'pc');
      return {daarlige};
    }""")
    ok181 = not r181['daarlige']
    results.append(('key_controls_keep_readable_contrast_in_both_layouts', ok181, r181))

    # v0.848: navnevokteren for «Mel og metoder»-boksen. Navnet staves for hånd
    # på FIRE flater (Mer-seksjonen, modal-tittelen, PC-menyraden, førstegangs-
    # tipsets «Mer → …»-peker) × to språk — nøyaktig skyggekonstant-fella
    # v0.833 tettet for metodenavnene med mN()-registeret. Boksnavnet har ingen
    # register, så vokteren håndhever to ting i stedet: (1) alle flatene sier
    # DET SAMME per språk, og (2) det de sier er fasiten — som etter v0.833-
    # prinsippet bor ETT sted: her. Et navnebytte koster da denne blokka +
    # flatene, og en flate som blir glemt feiler med flatenavnet i meldingen.
    r182 = page.evaluate("""() => {
      const svLang=window._lang;
      let svSett=null; try{ svSett=localStorage.getItem('pizzaTilbudSett'); }catch(e){}
      try{ localStorage.removeItem('pizzaTilbudSett'); }catch(e){}
      const hent=()=>{
        syncI18nUI(); renderTilbudTips();
        const tips=(document.getElementById('tilbud-tips')||{}).innerHTML||'';
        return {
          mer: document.getElementById('mob-tilbud-lbl').textContent.trim(),
          modal: document.getElementById('tilbud-modal-tittel').textContent.trim(),
          pcMeny: document.getElementById('pc-menu-tilbud').textContent.trim(),
          tips,
        };
      };
      window._lang='no'; const no=hent();
      window._lang='en'; const en=hent();
      if(svSett!==null){ try{ localStorage.setItem('pizzaTilbudSett',svSett); }catch(e){} }
      window._lang=svLang; syncI18nUI(); renderTilbudTips();
      return {no,en};
    }""")
    FASIT_TILBUD = {'no': '🎛️ Mel og metoder', 'en': '🎛️ Flour and methods'}
    feil182 = []
    for lang in ('no', 'en'):
        d = r182[lang]
        for flate in ('mer', 'modal', 'pcMeny'):
            if d[flate] != FASIT_TILBUD[lang]:
                feil182.append(f"{lang}/{flate}: {d[flate]!r}")
        if FASIT_TILBUD[lang] not in d['tips']:
            feil182.append(f"{lang}/tips peker ikke på navnet")
    results.append(('flour_and_methods_box_has_one_name_on_every_surface', not feil182,
                    {'avvik': feil182}))

    # v0.840 (skisse B, valgt av Rune): naar steketiden er kjent skal kortene
    # si hva vi ANBEFALER og se utilgjengelige ut der de ikke rekker. Meldt
    # inn fra et ekte valg (fre 23:42, stek loer 14:00): fire av seks kort var
    # umulige, bare svakt dempet (55 %), ingen anbefaling — og den VALGTE
    # metoden var en av de umulige, med oransje ramme og gronn hake, som leser
    # som en anbefaling. Dommeren for «anbefalt» er searchAllMethods, samme
    # som Smart-plan, memoisert (~75 ms → 1 ms ved gjentatt rendring).
    # Rekkefoelgen staar (skisse B) — det er kontrasten som gjoer jobben.
    r189 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      window._planChosen=true; setLayout('mob');
      S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.mode='end'; S.method='standard';
      const bake=new Date(Date.now()+14.3*3600000);
      document.getElementById('mob-ed').value=fd(bake);
      document.getElementById('mob-et').value=fT(bake);
      mobShowTab('settings'); mobMethodCards();
      const kort=()=>[...document.querySelectorAll('#mob-gmet > div')];
      const k=kort();
      // rekkefoelgen er UENDRET — det var hele poenget med skisse B
      ut.rekkefoelge = k.map(x=>x.dataset.v).join(',')==='standard,poolish,biga,mania,hurtig,kveld';
      const uegnet=k.filter(x=>x.dataset.fit==='nei').map(x=>x.dataset.v);
      const passer=k.filter(x=>x.dataset.fit==='ja').map(x=>x.dataset.v);
      // v0.842: bind til TOKENET, ikke til en hardkodet farge — fargene bor
      // naa i temapaletten (--uegnet-bg/--fit-varsel), og r191 vokter at de
      // gir lesbar kontrast i begge temaer.
      ut.uegnetErGraa = uegnet.length===4 && passer.length===2
        && k.filter(x=>x.dataset.fit==='nei' && x.dataset.v!==S.method)
             .every(x=>/--uegnet-bg/.test(x.style.background));
      // ANBEFALT staar paa NOEYAKTIG ett kort, og det maa vaere ett som rekker
      const anb=k.filter(x=>x.dataset.anbefalt==='1');
      ut.ettAnbefalt = anb.length===1 && anb[0].dataset.fit==='ja'
        && anb[0].textContent.startsWith('ANBEFALT');
      // ... og det skal vaere SAMME dommer som Smart-plan ville brukt
      const smart=searchAllMethods(bake).find(c=>c.feasible!==false);
      ut.sammeDommer = !!smart && anb[0].dataset.v===smart.snapshot.method;
      // valgt metode som IKKE rekker: fortsatt synlig som valgt, men i
      // varselfarge — ikke i graatt, og aldri som anbefaling
      const valgt=k.find(x=>x.dataset.v==='standard');
      ut.valgtUmuligVarsler = valgt.dataset.fit==='nei' && !valgt.dataset.anbefalt
        && /⚠️/.test(valgt.innerHTML) && /--fit-varsel/.test(valgt.innerHTML)
        && /✓/.test(valgt.innerHTML);
      // undertittelen teller
      ut.subTeller = /^2 metoder rekker til /.test(document.getElementById('wiz-s2-sub').textContent);
      // memoen: andre rendring skal vaere billig
      const t0=performance.now(); mobMethodCards(); ut.memoBillig=(performance.now()-t0)<25;
      // ... men den maa slippe gjennom en endring av ankeret. 3,2 t frem
      // rekker INGEN metode (hurtig trenger ~5 t) — da skal anbefalingen
      // forsvinne helt, ikke henge igjen fra forrige rendring, og
      // undertittelen skal si det rett ut. Fanget en feil i testen selv:
      // foerste utkast krevde at det fortsatt fantes én anbefaling.
      const naer=new Date(Date.now()+3.2*3600000);
      document.getElementById('mob-ed').value=fd(naer);
      document.getElementById('mob-et').value=fT(naer);
      mobMethodCards();
      ut.memoFoelgerAnker = kort().filter(x=>x.dataset.anbefalt==='1').length===0
        && kort().filter(x=>x.dataset.fit==='ja').length===0
        && /^Ingen metoder rekker til /.test(document.getElementById('wiz-s2-sub').textContent);
      // start-modus: ingen dom, ingen anbefaling, fast undertekst
      S.mode='start'; mobMethodCards();
      ut.startModusUroert = kort().every(x=>!x.dataset.fit && !x.dataset.anbefalt)
        && /usikker/.test(document.getElementById('wiz-s2-sub').textContent);
      S.mode='end';
      return ut;
    }""")
    ok189 = all(r189.values())
    results.append(('method_cards_flag_the_recommendation_and_grey_out_what_cannot_fit', ok189, r189))

    # v0.841: PC-kortene fikk samme behandling som mobilkortene (v0.840).
    # Foer dette hadde PC INGEN dom i det hele tatt — methodFitNote leste
    # mob-feltene og returnerte null paa PC. Naa er ankerlesingen layout-blind
    # (eatEls, samme moenster som winEls i v0.802), saa begge flater bruker
    # samme methodFitNote og samme anbefaltMetode. Testen laaser 1:1: for
    # samme oppsett skal PC og mobil gi IDENTISK dom og anbefaling — ellers er
    # vi tilbake til to dommere, bare fordelt paa to skjermer.
    r190 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      window._planChosen=true;
      S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.mode='end'; S.method='standard';
      const bake=new Date(Date.now()+14.3*3600000);
      // mobil foerst — fasit
      setLayout('mob');
      document.getElementById('mob-ed').value=fd(bake);
      document.getElementById('mob-et').value=fT(bake);
      mobShowTab('settings'); mobMethodCards();
      const mob=[...document.querySelectorAll('#mob-gmet > div')]
        .map(x=>x.dataset.v+':'+x.dataset.fit+':'+(x.dataset.anbefalt||'0'));
      // saa PC
      setLayout('pc');
      document.getElementById('ed').value=fd(bake);
      document.getElementById('et').value=fT(bake);
      mCards();
      const k=[...document.querySelectorAll('#gmet .mc')];
      const pc=k.map(x=>x.dataset.v+':'+x.dataset.fit+':'+(x.dataset.anbefalt||'0'));
      ut.pcLikMobil = pc.join(',')===mob.join(',') && pc.length===6;
      ut.pcHarDom = k.filter(x=>x.dataset.fit==='nei').length===4
                 && k.filter(x=>x.dataset.fit==='ja').length===2;
      ut.pcGraaKlasse = k.filter(x=>x.dataset.fit==='nei' && x.dataset.v!==S.method)
                         .every(x=>x.classList.contains('mc-uegnet'));
      const anb=k.filter(x=>x.dataset.anbefalt==='1');
      ut.pcAnbefalt = anb.length===1 && anb[0].classList.contains('mc-anbefalt')
        && !!anb[0].querySelector('.mc-anb-merke');
      const valgt=k.find(x=>x.dataset.v==='standard');
      ut.pcValgtUmuligVarsler = valgt.dataset.fit==='nei' && !valgt.dataset.anbefalt
        && /⚠️/.test(valgt.textContent)
        && valgt.querySelector('.mc-fit').classList.contains('advarsel')
        && !valgt.classList.contains('mc-uegnet');
      ut.pcTeller = /^— 2 rekker til /.test((document.querySelector('#gmet-wrap .lbl .mc-teller')||{textContent:''}).textContent);
      // KILDEBEVIS: over er BEGGE feltsett satt, saa PC kunne «bestaa» ved aa
      // lese mobilfeltene — mutasjonsrunden avslorte nettopp det. Toem
      // mob-feltene: en PC-bruker som aldri har roert mobilvisningen skal
      // fortsatt faa dommen, og den maa komme fra ed/et.
      const _md=document.getElementById('mob-ed').value, _mt=document.getElementById('mob-et').value;
      document.getElementById('mob-ed').value=''; document.getElementById('mob-et').value='';
      mCards();
      const kun=[...document.querySelectorAll('#gmet .mc')];
      ut.pcLeserEgneFelt = kun.filter(x=>x.dataset.fit==='nei').length===4
        && kun.filter(x=>x.dataset.fit==='ja').length===2
        && kun.filter(x=>x.dataset.anbefalt==='1').length===1;
      document.getElementById('mob-ed').value=_md; document.getElementById('mob-et').value=_mt;
      mCards();
      // gjentatt rendring maa ikke stable opp elementer (mCards kalles ofte)
      mCards(); mCards();
      ut.ingenDubletter=[...document.querySelectorAll('#gmet .mc')]
        .every(x=>x.querySelectorAll('.mc-fit').length<=1 && x.querySelectorAll('.mc-anb-merke').length<=1);
      // start-modus fjerner alt igjen
      S.mode='start'; mCards();
      ut.pcStartRydder=[...document.querySelectorAll('#gmet .mc')]
        .every(x=>!x.dataset.fit && !x.querySelector('.mc-fit')
                  && !x.classList.contains('mc-uegnet') && !x.classList.contains('mc-anbefalt'))
        && !document.querySelector('#gmet-wrap .lbl .mc-teller');
      S.mode='end'; setLayout('mob');
      return ut;
    }""")
    ok190 = all(r190.values())
    results.append(('pc_method_cards_match_mobile_verdict_one_to_one', ok190, r190))

    # v0.842: kontrasten paa de nye korttilstandene, i BEGGE temaer og BEGGE
    # layouter. Meldt inn med skjermbilde: ANBEFALT-kortet sto lyst med lys
    # tekst i moerkt tema — jeg hadde hardkodet #eaf6ee/#0F6E56 i stedet for aa
    # gaa gjennom temaets tokens. Naa er alle tre tilstandene tokens
    # (--anb-*/--uegnet-*/--fit-*), definert per tema som resten av paletten.
    #
    # NB for fremtidige maalinger: .mc har transition .15s, saa
    # getComputedStyle rett etter mCards() gir en MIDT-I-OVERGANGEN-farge.
    # Det kostet meg tre feilsoekingsrunder: CSS-en var riktig hele tiden,
    # men proben leste den gamle bakgrunnen. Derfor ventingen under.
    #
    # Terskelen er AA (4,5:1) for alt v0.840–0.842 innfoerer. Unntaket som
    # IKKE er vaart: PC-kortets hvite tittel paa oransje valgt-flate ligger
    # paa 3,6:1 — eksisterende PC-stil fra foer, notert som kjent gjeld.
    r191 = page.evaluate("""async () => {
      resetTestState();
      window._lang='no'; const ut={}; const maalinger={};
      const L2=c=>{const m=/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/.exec(c); if(!m) return null;
        const f=x=>{x=+x/255; return x<=0.03928?x/12.92:Math.pow((x+0.055)/1.055,2.4);};
        return 0.2126*f(m[1])+0.7152*f(m[2])+0.0722*f(m[3]);};
      const kr=(a,b)=>{const x=L2(a),y=L2(b); if(x==null||y==null) return 0;
        return Math.round(((Math.max(x,y)+0.05)/(Math.min(x,y)+0.05))*100)/100;};
      const bake=new Date(Date.now()+14.3*3600000);
      for(const tema of ['dark','light']){
        for(const lay of ['mob','pc']){
          try{ setTheme(tema); }catch(e){ document.body.classList.toggle('theme-light', tema==='light'); }
          setLayout(lay);
          S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.mode='end'; S.method='standard';
          window._planChosen=true;
          document.getElementById(lay==='mob'?'mob-ed':'ed').value=fd(bake);
          document.getElementById(lay==='mob'?'mob-et':'et').value=fT(bake);
          if(lay==='mob'){ mobShowTab('settings'); mobMethodCards(); } else { mCards(); }
          await new Promise(r=>setTimeout(r,400));   // se kommentaren over
          const kort=[...document.querySelectorAll(lay==='mob'?'#mob-gmet > div':'#gmet .mc')];
          for(const [merke,k] of [['anb',kort.find(x=>x.dataset.anbefalt==='1')],
                                  ['uegnet',kort.find(x=>x.dataset.fit==='nei'&&x.dataset.v!==S.method)],
                                  ['valgt',kort.find(x=>x.dataset.v===S.method)]]){
            if(!k){ maalinger[tema+'/'+lay+'/'+merke]='MANGLER'; continue; }
            const bg=getComputedStyle(k).backgroundColor;
            const fitEl=lay==='mob'
              ? [...k.querySelectorAll('div')].find(x=>/passer|rekker/.test(x.textContent))
              : k.querySelector('.mc-fit');
            const navnEl=lay==='mob'?k.querySelector('div:not([style*=absolute])'):k.querySelector('.mc-t');
            const cNavn=navnEl?kr(bg,getComputedStyle(navnEl).color):0;
            const cFit=fitEl?kr(bg,getComputedStyle(fitEl).color):0;
            maalinger[tema+'/'+lay+'/'+merke]=cNavn+' / '+cFit;
            // valgt-kortets TITTEL paa PC er gammel stil (hvit paa oransje) —
            // holdes utenfor; fit-teksten der er vaar og maa holde maal.
            const hopperNavn = (merke==='valgt' && lay==='pc');
            if(!hopperNavn && cNavn<4.5) ut['navn_'+tema+'_'+lay+'_'+merke]=false;
            if(cFit<4.5) ut['fit_'+tema+'_'+lay+'_'+merke]=false;
          }
        }
      }
      try{ setTheme('dark'); }catch(e){}
      setLayout('mob');
      ut.alleOverAA = Object.keys(ut).length===0;
      ut.maalinger = maalinger;
      return ut;
    }""")
    ok191 = r191.get('alleOverAA') is True
    results.append(('method_card_states_keep_AA_contrast_in_both_themes', ok191, r191))

    # v0.843: setter du en steketid som den valgte metoden ikke rekker, bytter
    # appen til den anbefalte i stedet for aa la deg staa i det umulige valget.
    # Meldt inn: «velger steketid i dag 15:00 → Langtidsdeig staar valgt og
    # rekker ikke, mens Hurtigdeig og Kveldsdeig passer godt. En av de to
    # burde vaert valgt.» Speilbildet av ensureFeasibleBakeTime, som flytter
    # TIDEN naar du velger metode.
    #
    # Tre ting testen laaser, alle tre fra feil funnet under bygging:
    #  1) HELE kandidaten byttes (metode + varighet). Foerste utkast satte bare
    #     metoden — probe med 5 t igjen ga «byttet til Hurtigdeig» mens
    #     S.hurtigH=5 fortsatt sto, saa kortet sa «rekker ikke» rett etterpaa.
    #  2) Har du valgt metoden SELV, roerer appen den aldri.
    #  3) Angre tar deg tilbake til baade metode og varighet, og skrur av
    #     autobyttet — ellers ville neste tastetrykk byttet paa nytt.
    r192 = page.evaluate("""() => {
      resetTestState();
      window._lang='no'; const ut={};
      setLayout('mob'); window._planChosen=true;
      window._metodeValgtAvBruker=false; window._autoByttet=null;
      S.type='napoletana'; S.mel=500; S.hydro=65; S.temp=22; S.mode='end'; S.method='standard'; S.cold=24;
      const d=document.getElementById('mob-ed'), t=document.getElementById('mob-et');
      const bake=new Date(Date.now()+5*3600000);
      d.value=fd(bake); t.value=fT(bake);
      mobShowTab('settings');
      const foerMetode=S.method;
      d.dispatchEvent(new Event('change',{bubbles:true}));
      ut.byttetVekkFraUmulig = S.method!==foerMetode;
      // ... og den nye metoden maa faktisk rekke — MED varigheten som fulgte med
      const fitEtter=methodFitNote(S.method);
      ut.nyMetodeRekker = !!fitEtter && !fitEtter.dim;
      const valgtKort=[...document.querySelectorAll('#mob-gmet > div')].find(x=>x.dataset.v===S.method);
      ut.kortetSierPasser = !!valgtKort && valgtKort.dataset.fit==='ja';
      // v0.844: fra-metoden var appens FORHÅNDSVALG (DEF.method) — da skal
      // meldingen ikke si «byttet fra», for brukeren valgte den aldri. Meldt
      // inn med skjermbilde. «Byttet til»-formen er reservert for en fra-
      // metode som faktisk var et tidligere valg (testes lenger ned).
      const m1=(document.getElementById('mob-autobytt')||{textContent:''}).textContent;
      ut.melding = /er valgt/.test(m1) && /forhåndsvalget/.test(m1) && !/Byttet til/.test(m1);
      // Angre: tilbake til baade metode og varighet
      const varighetFoerAngre=S.hurtigH;
      angreAutoBytt();
      ut.angreGirTilbake = S.method===foerMetode && S.cold===24;
      ut.meldingBorte = (document.getElementById('mob-autobytt')||{textContent:''}).textContent.trim()==='';
      // ... og appen skal ikke bytte paa nytt etterpaa
      t.dispatchEvent(new Event('change',{bubbles:true}));
      ut.ikkeByttetIgjen = S.method===foerMetode;
      // Bevisst valg respekteres: du trykker selv paa et umulig kort
      window._metodeValgtAvBruker=false; window._autoByttet=null; S.method='standard';
      [...document.querySelectorAll('#mob-gmet > div')].find(x=>x.dataset.v==='biga').onclick();
      ut.bevisstValgSatt = S.method==='biga';
      d.dispatchEvent(new Event('change',{bubbles:true}));
      ut.bevisstValgBeholdt = S.method==='biga';
      // Fra-metode som IKKE er forhåndsvalget (f.eks. gjenopprettet oppsett):
      // da ER det et bytte, og meldingen skal si det.
      window._metodeValgtAvBruker=false; window._autoByttet=null; S.method='poolish';
      // klikket paa biga-kortet over flyttet steketiden ~2 doegn fram
      // (ensureFeasibleBakeTime) — sett den tilbake til +5 t, ellers rekker
      // poolish plutselig og det finnes ingenting aa bytte fra.
      d.value=fd(bake); t.value=fT(bake);
      d.dispatchEvent(new Event('change',{bubbles:true}));
      const m2=(document.getElementById('mob-autobytt')||{textContent:''}).textContent;
      ut.ekteBytteSiesFra = /Byttet til/.test(m2) && /Poolish/.test(m2);
      window._metodeValgtAvBruker=false; window._autoByttet=null; S.method='standard';
      // «Jeg begynner naa» har ingen frist — ingen bytte
      window._metodeValgtAvBruker=false; window._autoByttet=null;
      S.mode='start'; S.method='standard';
      d.dispatchEvent(new Event('change',{bubbles:true}));
      ut.startModusUroert = S.method==='standard' && !window._autoByttet;
      S.mode='end'; window._metodeValgtAvBruker=false; window._autoByttet=null;
      return ut;
    }""")
    ok192 = all(r192.values())
    results.append(('baking_time_that_kills_the_method_switches_to_the_recommended_one', ok192, r192))

    # ------- r193 (v0.849): engangs språkstripe for nye brukere -------
    # Meldt inn: «Når ny bruker starter. Gi han beskjed om at språk kan
    # endres.» Appen har gjettet språk siden v6.26 uten å si fra, og bryteren
    # bor under Mer → Språk — som ikke finnes i PC-visningen i det hele tatt.
    # Stripa vises KUN når brukeren verken har valgt språk (pizzaLang) eller
    # lukket den før (pizzaSpraakHilstSett); begge handlinger setter spor, så
    # den kommer aldri igjen. Setningen om alternativet står på DET ANDRE
    # språket — den som trenger utveien er den som ikke leser appens valg.
    r193 = page.evaluate("""(() => {
      const foer = { lang: localStorage.getItem('pizzaLang'),
                     flagg: localStorage.getItem('pizzaSpraakHilstSett'),
                     uiLang: window._lang };
      const mobEl = () => document.getElementById('mob-spraak-hilsen');
      const pcEl  = () => document.getElementById('pc-spraak-hilsen');
      try {
        // 1) Ny bruker (ingen spor) → stripa vises i BEGGE visninger. v0.876:
        //    appen er på norsk (nb-NO), så HELE stripeteksten står på engelsk
        //    — den som trenger den, leser ikke norsk (blanding meldt inn).
        localStorage.removeItem('pizzaLang');
        localStorage.removeItem('pizzaSpraakHilstSett');
        window._lang='no';
        renderSpraakHilsen();
        const nyBrukerSerStripa = !!mobEl().innerHTML && !!pcEl().innerHTML;
        const norskVariant = mobEl().innerHTML.includes('This app is in Norwegian')
          && mobEl().innerHTML.includes('You can use it in English')
          && !mobEl().innerHTML.includes('Appen er på norsk')
          && !mobEl().innerHTML.includes('Du kan endre');

        // 2) Trykk på English-knappen: språket byttes, valget lagres, og
        //    stripa forsvinner fra begge visninger.
        velgSpraakHilsen('en');
        const valgByttetSpraak = window._lang==='en'
          && localStorage.getItem('pizzaLang')==='en'
          && mobEl().innerHTML==='' && pcEl().innerHTML==='';

        // 3) Med lagret språkvalg vises stripa aldri — selv uten flagget.
        localStorage.removeItem('pizzaSpraakHilstSett');
        renderSpraakHilsen();
        const valgtSpraakStopperStripa = mobEl().innerHTML==='' && !skalViseSpraakHilsen();

        // 4) Engelsk-varianten: gjettet engelsk → HELE stripeteksten på norsk
        //    (v0.876) — veien tilbake skal leses av den norskspråklige.
        localStorage.removeItem('pizzaLang');
        window._lang='en';
        renderSpraakHilsen();
        const enVariant = mobEl().innerHTML.includes('Appen er på engelsk')
          && mobEl().innerHTML.includes('Den finnes også på norsk')
          && !mobEl().innerHTML.includes('This app is in English')
          && !mobEl().innerHTML.includes('You can change');

        // 5) ✕ (lukk uten å velge): ingenting lagres som språk, men flagget
        //    settes og stripa er borte for godt.
        velgSpraakHilsen(null);
        const lukkUtenValg = localStorage.getItem('pizzaLang')===null
          && localStorage.getItem('pizzaSpraakHilstSett')==='1'
          && mobEl().innerHTML==='' && !skalViseSpraakHilsen();

        return { nyBrukerSerStripa, norskVariant, valgByttetSpraak,
                 valgtSpraakStopperStripa, enVariant, lukkUtenValg };
      } finally {
        // Gjenopprett miljøet nøyaktig: suiten er norsk (nb-NO, _lang='no').
        if (foer.lang===null) localStorage.removeItem('pizzaLang');
        else localStorage.setItem('pizzaLang', foer.lang);
        if (foer.flagg===null) localStorage.removeItem('pizzaSpraakHilstSett');
        else localStorage.setItem('pizzaSpraakHilstSett', foer.flagg);
        window._lang = foer.uiLang;
        try { syncI18nUI(); } catch(e) {}
        try { renderSpraakHilsen(); } catch(e) {}
      }
    })()""")
    ok193 = all(r193.values())
    results.append(('new_user_is_told_the_language_can_be_changed', ok193, r193))

    # ------- r194 (v0.850): poolish-pausens temperering kan ikke ligge før pausen -------
    # Funnet av egenskapsfuzzen (400 tilfeldige oppsett mot kronologi-invarianten):
    # med poolishPauseH=2 lå «🌡 Ta poolish ut — temperer» én time FØR pausestart,
    # fordi temperAt=mixAt−poolishTemperMin() aldri ble klampet mot pausens lengde
    # (pauseKaldMin klampes til 0, men tidspunktet fikk stå). UI-et tilbyr bare
    # 6/12/18t, så tilfellet nås via lagrede oppsett — kjeden skal likevel være
    # fysisk konsistent uansett hvor verdien kommer fra.
    page.evaluate("resetTestState()")
    r194 = page.evaluate("""(() => {
      S.method='poolish'; S.type='napoletana'; S.poolishCold=false; S.mode='end';
      S.poolishH=14; S.temp=22; S.mel=500; S.hydro=65;
      const anchor=new Date(2027,2,20,18,0);
      const kron=steg=>steg.every((s,i)=>i===0||new Date(s.at)>=new Date(steg[i-1].at));

      // Lovlig pause (6t): kald fase + temperering deler pausen nøyaktig.
      S.poolishPauseH=6;
      const s6=rawSteps(anchor);
      const pause=s6.find(s=>s.title.includes('Kjøleskapspause'));
      const temper6=s6.find(s=>s.title.includes('temperer'));
      const tMin=poolishTemperMin();
      const lovligPauseDeles = !!pause && !!temper6
        && pause.dur===6*60-tMin
        && (new Date(temper6.at)-new Date(pause.at))===pause.dur*60000;
      const kron6=kron(s6);

      // Kort pause (2t < temperbehovet 3t): tempereringen klampes til pausen,
      // ingen tom «kald fase» vises, og ta-ut ligger aldri før poolishen er klar.
      S.poolishPauseH=2;
      const s2=rawSteps(anchor);
      const rdy=new Date(new Date(s2[0].at).getTime()+S.poolishH*3600000);
      const temper2=s2.find(s=>s.title.includes('temperer'));
      const ingenTomPause=!s2.some(s=>s.title.includes('Kjøleskapspause'));
      const temperIkkeFoerKlar=!!temper2 && new Date(temper2.at)>=rdy;
      const kron2=kron(s2);

      // Rendringslaget etter atferdstestene arver S — rydd helt opp.
      resetTestState();
      return { lovligPauseDeles, kron6, ingenTomPause, temperIkkeFoerKlar, kron2 };
    })()""")
    ok194 = all(r194.values())
    results.append(('poolish_pause_tempering_cannot_precede_the_pause', ok194, r194))

    # ------- r195 (v0.850): hurtig-kjeden står i klokkerekkefølge -------
    # Samme fuzz-funn, andre klasse: «Sett på ovnen» (stek − 45 min i vanlig
    # ovn) hører lovlig hjemme FØR «Form emner» på korte deiger (2t ved 28°C:
    # ovnen trenger 45 min, form+etterheving tar 26) — men v0.810-byttet
    # håndterte bare ovn-mot-etterheving, så steget sto midt i lista med
    # tidligere klokkeslett enn naboen over. Kjeden sorteres nå etter tid;
    # rådet (fyr ovnen før du former) var riktig hele veien.
    page.evaluate("resetTestState()")
    r195 = page.evaluate("""(() => {
      S.method='hurtig'; S.type='newyork'; S.hurtigH=2; S.temp=28;
      S.oven='vanlig'; S.mode='start';
      const anchor=new Date(2027,2,20,17,0);
      const steg=hurtigSteps(anchor).steps;
      const kron=steg.every((s,i)=>i===0||new Date(s.at)>=new Date(steg[i-1].at));
      const iOvn=steg.findIndex(s=>s.title.includes('Sett på ovnen'));
      const iForm=steg.findIndex(s=>s.title.includes('Form emner'));
      const ovnFoerForm=iOvn>=0 && iForm>=0 && iOvn<iForm
        && new Date(steg[iOvn].at)<=new Date(steg[iForm].at);
      const sisteErStek=steg[steg.length-1].title.includes('Strekk og stek');
      // Rendringslaget etter atferdstestene arver S — uten denne sto
      // S.oven='vanlig' igjen og veltet render-baselinene med én ovnsrad.
      resetTestState();
      return { kron, ovnFoerForm, sisteErStek };
    })()""")
    ok195 = all(r195.values())
    results.append(('hurtig_step_chain_is_in_clock_order', ok195, r195))

    # ------- r196 (v0.851): kickstart-teksten er kjedebevisst + honning i kopien -------
    # Ekstern gjennomgang av en ekte v0.850-plan fant to ting: (1) kickstart-
    # malen var skrevet for hurtig/kveld der steget kommer FØRST («resten av
    # vannet tilsettes i neste steg»), men Langtidsdeig gjenbruker steget ETTER
    # autolysen — da var restvannet alt i bollen og setningen en intern
    # motsigelse. (2) Honningen fra kickstarten sto bare i stegets trenger-
    # liste, ikke i kopiens INGREDIENSER. Why-teksten på gjær+salt-steget
    # gjentok dessuten «gjæren løses i vannet du holdt av» om noe som alt var
    # gjort i steget før.
    page.evaluate("resetTestState()")
    r196 = page.evaluate("""(() => {
      const anchor=new Date(2027,2,20,18,0);
      S.mode='end'; S.type='napoletana'; S.mel=500; S.hydro=65;
      S.method='standard';
      const st=rawSteps(anchor);
      const kickS=st.find(x=>x.title.includes('kickstart'));
      const standardSierAllerede = kickS.desc.includes('allerede i deigen fra autolysen')
        && !kickS.desc.includes('tilsettes i neste steg');
      const whyUtenEkko = !st.find(x=>x.title.includes('Tilsett gjær')).why.includes('holdt av fra autolysen');
      S.method='hurtig';
      const hurtigSierNeste = hurtigSteps(anchor).steps[0].desc.includes('tilsettes i neste steg');
      S.method='kveld';
      const kveldSierNeste = kveldSteps(anchor).steps[0].desc.includes('tilsettes i neste steg');
      S.method='standard';
      const eksportHarHonning = planTekst(rawSteps(anchor)).includes('Honning: 1 ts');
      S.method='poolish';
      const poolishUtenHonning = !planTekst(rawSteps(anchor)).includes('Honning');
      resetTestState();
      return { standardSierAllerede, whyUtenEkko, hurtigSierNeste, kveldSierNeste,
               eksportHarHonning, poolishUtenHonning };
    })()""")
    ok196 = all(r196.values())
    results.append(('kickstart_text_matches_its_chain_and_honey_is_in_the_copy', ok196, r196))

    # ------- r197 (v0.878): Om-siden — innhold, språk og delelenken #om -------
    # Salgsteksten bor i buildOmHTML og nås fra Mer-fanen, PC-menyen og
    # direktelenken ultimatepizza.netlify.app/#om (hashchange-lytter + boot-
    # sjekk; boot-veien deler kode med lytteren, så testen dekker lytteren).
    # Lukking fra delelenken rydder ankeret — ellers åpner en reload modalen igjen.
    page.evaluate("resetTestState()")
    r197a = page.evaluate("""(() => {
      const foer = { lang: localStorage.getItem('pizzaLang'), uiLang: window._lang };
      try {
        window._lang='no';
        openOmModal();
        const aapnerMedTekst = document.getElementById('om-modal').style.display==='flex'
          && document.getElementById('om-modal-body').innerHTML.includes('Når vil du spise pizza')
          && document.getElementById('om-modal-body').innerHTML.includes('MCP-server');
        location.hash='#om';
        closeOmModal();
        const lukkerOgRydderAnker = document.getElementById('om-modal').style.display==='none'
          && location.hash==='';
        window._lang='en';
        openOmModal();
        const engelskVariant = document.getElementById('om-modal-body').innerHTML.includes('When do you want to eat pizza')
          && document.getElementById('om-modal-tittel').textContent.includes('About');
        closeOmModal();
        const menyRader = !!document.getElementById('mer-om') && !!document.getElementById('pc-menu-om');
        return { aapnerMedTekst, lukkerOgRydderAnker, engelskVariant, menyRader };
      } finally {
        if (foer.lang===null) localStorage.removeItem('pizzaLang');
        else localStorage.setItem('pizzaLang', foer.lang);
        window._lang = foer.uiLang;
        try { syncI18nUI(); } catch(e) {}
      }
    })()""")
    # Delelenken: å SETTE hash skal åpne modalen via hashchange-lytteren.
    page.evaluate("location.hash='#om'")
    page.wait_for_timeout(150)
    r197b = page.evaluate("""(() => {
      const aapnetAvLenke = document.getElementById('om-modal').style.display==='flex';
      closeOmModal();
      resetTestState();
      return { aapnetAvLenke };
    })()""")
    r197 = {**r197a, **r197b}
    ok197 = all(r197.values())
    results.append(('about_page_opens_translates_and_answers_the_share_link', ok197, r197))


# v0.837: gruppene er nå LISTER av segmenter. Grupperingen utad er uendret
# (--gruppe 6 kjører hele gamle gruppe 6, i samme rekkefølge) — segmentene
# finnes fordi vinke-/klappetestene er SANNTIDSVENTING (ekte kamera-/lydstrøm,
# målt: 38 av 59 s ren testtid) og dermed kan overlappe andre shards nesten
# gratis i parallellkjøringen. Kuttene er rene: ingen test flyttet/omdøpt.
_ATFERDSGRUPPER = [
    [_atferd_1],
    [_atferd_2],
    [_atferd_3],
    [_atferd_4a, _atferd_4b],
    [_atferd_5],
    [_atferd_6a, _atferd_6b, _atferd_6c],
    [_atferd_7a, _atferd_7b],
]
# Segmentnøkkel ('4b') → funksjon + kanonisk sorteringsposisjon for rapporten.
_SEGMENTER = {}
for _gnr, _seg in enumerate(_ATFERDSGRUPPER, start=1):
    for _snr, _fn in enumerate(_seg):
        _SEGMENTER[_fn.__name__.replace('_atferd_', '')] = (_gnr, _snr, _fn)


def _gruppe_for_navn():
    """Bygger navn -> gruppenummer ved aa lese DENNE fila. Selvvedlikeholdende:
    legger jeg til en test havner den i riktig gruppe uten at noen liste maa
    oppdateres for haand - og en liste som vedlikeholdes for haand blir feil."""
    kart, g = {}, 0
    with open(os.path.abspath(__file__), encoding="utf-8") as f:
        for linje in f:
            # v0.837: segmentbokstaven ('4b') hører til samme GRUPPE (4).
            m = re.match(r"def _atferd_(\d+)[a-z]?\(", linje)
            if m:
                g = int(m.group(1)); continue
            m = re.search(r"results\.append\(\(\s*'([^']+)'", linje)
            if m and g:
                kart[m.group(1)] = g
    return kart


def velg_grupper(monster=None, gruppenr=None):
    """Hvilke grupper skal kjores? Uten filter: alle."""
    if gruppenr:
        return sorted(set(gruppenr))
    if not monster:
        return list(range(1, len(_ATFERDSGRUPPER) + 1))
    kart = _gruppe_for_navn()
    return sorted({g for navn, g in kart.items() if monster.lower() in navn.lower()})


def _installer_testhjelpere(page):
    """v0.837: window-hjelperne (resetTestState, setSafeFutureEatDate ...)
    trukket ut av run_behavioral_tests, så parallell-shardene kan kjøre
    enkeltsegmenter uten å gå via gruppeløypa. Idempotent — å definere
    funksjonene på nytt på samme side er harmløst."""
    # v5.93: delt hjelper som nullstiller global tilstand testene deler —
    # _dismissedWarnings, _acceptedConflicts, _pizzatidSchedule, S, og
    # eat-dato-feltene. Rotårsaken til tre tester som feilet sent på kvelden:
    # de leste ambient mob-ed/mob-et i stedet for å sette en egen, trygt
    # fremtidig dato, og arvet dermed hva en TIDLIGERE test hadde satt der.
    # setSafeFutureEatDate(daysOut, hh) setter et trygt langt-fram tidspunkt —
    # trygt uansett S.cold (opptil 144t) og uansett hvilken time på døgnet
    # selve testsuiten kjøres.
    page.evaluate("""() => {
      window.resetTestState = function(){
        try{ _dismissedWarnings.clear(); }catch(e){}
        try{ _acceptedConflicts.clear(); }catch(e){}
        const wd=[['16:00','23:30'],['06:30','08:00']], we=[['06:00','23:00'],null];
        window._pizzatidSchedule = {mon:wd,tue:wd,wed:wd,thu:wd,fri:wd,sat:we,sun:we};
        Object.keys(DEF).forEach(k => S[k]=DEF[k]);
        window._returnTo = null;
        window._wizEnteredOnce = false;
      };
      // daysOut bør være minst ~7 for å tåle S.cold opp til 144t + margin mot
      // at suiten kjøres sent på kvelden. weekday: 0=søn..6=lør, eller null
      // for "bare N dager fram, uansett ukedag".
      window.setSafeFutureEatDate = function(daysOut, hh, weekday){
        hh = (hh==null) ? 18 : hh;
        const d = new Date();
        d.setDate(d.getDate() + daysOut);
        if (weekday != null){
          while (d.getDay() !== weekday) d.setDate(d.getDate() + 1);
        }
        d.setHours(hh, 0, 0, 0);
        const p2 = n => String(n).padStart(2,'0');
        const dEl=document.getElementById('mob-ed'), tEl=document.getElementById('mob-et');
        if (dEl) dEl.value = d.getFullYear()+'-'+p2(d.getMonth()+1)+'-'+p2(d.getDate());
        if (tEl) tEl.value = p2(hh)+':00';
        return d.toISOString();
      };
      // v5.93: en fast "trygg" time holdt IKKE — bakoverplanlagt miksestart
      // kan uansett havne i natten (23-06), avhengig av total varighet og
      // hvilken time "nå" faktisk er. I stedet for å gjette et tidspunkt,
      // SØKER denne etter et som faktisk gir null konflikt akkurat nå, for
      // gjeldende S/metode/pizzatid — samme prinsipp som findAnchorShift.
      window.setCleanFutureEatDate = function(daysOut){
        for (const hh of [13,14,15,12,16,11,17,10,18]){
          setSafeFutureEatDate(daysOut, hh);
          let steps=null;
          try{ steps = computeCurrentSteps(); }catch(e){ continue; }
          if (steps && !firstStepConflict(steps)) return true;
        }
        return false;
      };
    }""")


def run_behavioral_tests(page, grupper=None):
    """
    Tester som ikke passer inn i frys-tallene-mønsteret over — de sjekker
    ATFERD (hvilket valg søket gjør), ikke bare rene tall. Hver av disse
    kom fra en reell bug funnet og fikset i samtalen.
    """
    results = []
    _installer_testhjelpere(page)


    valgte = grupper if grupper else list(range(1, len(_ATFERDSGRUPPER) + 1))
    for nr in valgte:
        # v0.835: hver gruppe starter fra standardtilstand — samme utgangspunkt
        # som en `--gruppe N`-delkjøring har. Før arvet gruppe N alt gruppe N-1
        # etterlot seg, så full kjøring og delkjøring kunne svare ulikt (målt:
        # invariant 118c «fant» kald poolish kun i delkjøring). Innad i en
        # gruppe består rekkefølgen som før — det er grensene som nå er rene,
        # og det er grensene som gjør gruppene delbare (parallellkjøringen).
        # v0.837: reset per SEGMENT, ikke per gruppe — da har et segment samme
        # utgangspunkt enten det kjøres i sin gruppe (her) eller alene i en
        # parallell shard, og de to veiene kan ikke svare ulikt.
        for fn in _ATFERDSGRUPPER[nr - 1]:
            _kjor_segment(page, fn, results)
    return results


def _kjor_segment(page, fn, results):
    page.evaluate("""() => {
      resetTestState();
      try{ syncMobControls(); }catch(e){}
      window._planChosen = true;
    }""")
    fn(page, results)
def run_render_layer_tests(page, baseline):
    """
    Fryser HTML-utdataen fra oppskrift-rad-rendringen (recipeRowsHTML +
    baseIngredientRows), for både PC og mobil, for to metoder som har ulikt
    antall hale-rader (standard: kjøleskap+romtemp+ovn; hurtig: steking+
    romtemp+ovn på PC, kun steking på mobil). Lagt til i forbindelse med
    v5.62-sammenslåingen av recipeRowsHTML/mobRecipeRowsHTML, som var det
    laget uten testdekning i den arkitektoniske gjennomgangen 24.07.2026.
    """
    results = []
    cases = [
        ("standard_pc", "standard", False, "#p-recipe .rec"),
        ("standard_mobil", "standard", True, "#mob-recipe-content .mob-rec"),
        ("hurtig_pc", "hurtig", False, "#p-recipe .rec"),
        ("hurtig_mobil", "hurtig", True, "#mob-recipe-content .mob-rec"),
        ("kveld_pc", "kveld", False, "#p-recipe .rec"),
        ("kveld_mobil", "kveld", True, "#mob-recipe-content .mob-rec"),
    ]
    for key, method, mob, selector in cases:
        setup = f"""() => {{
          S.mode='start'; S.type='napoletana'; S.method='{method}';
          S.mel=500; S.hydro=65; S.cold=48; S.temp=22; S.meltype='doppio_zero';
          S.hurtigH=4; S.kveldH=10;
          setLayout('{"mob" if mob else "pc"}');
        }}"""
        page.evaluate(setup)
        html = page.eval_on_selector(selector, "el => el.innerHTML")
        expected = baseline.get("_render_layer", {}).get(key)
        ok = (html == expected)
        results.append((f"render_{key}_matches_baseline", ok, {"got_len": len(html or ""), "expected_len": len(expected or "")}))

    # PC/mobil 1:1-invariant (Runes krav 24.07.2026): innholdet (rader, labels,
    # verdier) skal være identisk — kun CSS-klassenavn (rrow/mob-rrow osv.) og
    # et harmløst tomt class=""-attributt på mobil-siden skal skille dem.
    import re as _re
    def _normalize(html):
        html = (html or '').replace('mob-rrow', 'rrow').replace('mob-rval', 'rval')
        html = html.replace(' class=""', '')
        return _re.sub(r'\s+', ' ', html).strip()
    for method in ("standard", "hurtig", "kveld"):
        pc_html = baseline.get("_render_layer", {}).get(f"{method}_pc")
        mob_html = baseline.get("_render_layer", {}).get(f"{method}_mobil")
        ok = (_normalize(pc_html) == _normalize(mob_html))
        results.append((f"pc_mobil_1to1_{method}", ok, {"note": "innhold må matche på tvers av platform"}))
    return results


def main():
    # v0.789: --test/--gruppe kjorer bare et utvalg av atferdstestene. Full
    # kjoring er fortsatt standard, og fortsatt porten - delkjoring er for aa
    # holde loekka kort mens man jobber.
    argv = sys.argv[1:]
    monster, gruppenr, seriell = None, None, False
    rest = []
    i = 0
    while i < len(argv):
        if argv[i] == '--test' and i + 1 < len(argv):
            monster = argv[i + 1]; i += 2
        elif argv[i] == '--gruppe' and i + 1 < len(argv):
            gruppenr = [int(x) for x in argv[i + 1].split(',')]; i += 2
        elif argv[i] == '--seriell':
            # v0.835: full kjoring gaar parallelt som standard (maalt 86s -> ~35s).
            # --seriell er fallback for feilsoking: en prosess, en nettleser,
            # gruppene i rekkefolge — identisk rapportformat uansett vei.
            seriell = True; i += 1
        else:
            rest.append(argv[i]); i += 1
    grupper = velg_grupper(monster, gruppenr)
    delkjoring = len(grupper) < len(_ATFERDSGRUPPER)
    if monster and not grupper:
        print(f"Fant ingen test som matcher {monster!r}.")
        sys.exit(2)
    index_path = rest[0] if rest else "index.html"
    index_dir = os.path.dirname(os.path.abspath(index_path)) or "."
    baseline = load_full_baseline()

    # Gruppe 0 (v0.832): enhetslaget. Motorens rene funksjoner (interpLin,
    # kurvene, Q10, gjaerStyrke, navneregisteret ...) testes i node paa
    # millisekunder FOER nettleseren bootes. Feiler matematikken, feiler
    # porten her — med funksjonsnavn i meldingen i stedet for et scenario.
    # Kjoeres ogsaa ved delkjoring (--test/--gruppe): den koster ingenting.
    print("Gruppe 0 — enhetslag:")
    _enhet = subprocess.run(["node", os.path.join(index_dir, "test_enhet.mjs")],
                            capture_output=True, text=True)
    print(_enhet.stdout.rstrip())
    if _enhet.returncode != 0:
        if _enhet.stderr.strip():
            print(_enhet.stderr.rstrip())
        print("Enhetslaget FEILET — stopper foer nettleserkjoringen.")
        sys.exit(1)
    # Gruppe 0b (v0.835): serverfunksjonene — netlify/functions eier de delte
    # dataene (deiger, brukere/PIN, pizzatid ...) og hadde null dekning, til
    # tross for at et reelt datatap alt har bodd der (BACKLOG #2). Testes i
    # node mot en Map-basert blob-stubb; koster millisekunder.
    _fn = subprocess.run(["node", os.path.join(index_dir, "test_funksjoner.mjs")],
                         capture_output=True, text=True)
    print(_fn.stdout.rstrip())
    if _fn.returncode != 0:
        if _fn.stderr.strip():
            print(_fn.stderr.rstrip())
        print("Serverfunksjons-laget FEILET — stopper foer nettleserkjoringen.")
        sys.exit(1)
    # Gruppe 0c (v0.836): steglaget i node — steps.js regner de ti frosne
    # scenariene mot SAMME baseline_results.json som nettleserlaget, felt for
    # felt. Feiler matten eller en stegtekst-avhengighet, stopper porten her
    # med funksjonsnavn i meldingen, foer noen nettleser er startet.
    _steg = subprocess.run(["node", os.path.join(index_dir, "test_steg.mjs")],
                           capture_output=True, text=True)
    print(_steg.stdout.rstrip())
    if _steg.returncode != 0:
        if _steg.stderr.strip():
            print(_steg.stderr.rstrip())
        print("Steglaget FEILET — stopper foer nettleserkjoringen.")
        sys.exit(1)
    # Gruppe 0d (v0.852): MCP-laget — mcp_server.mjs spawnes som ekte prosess
    # og de frosne scenariene kjoeres gjennom selve stdio-protokollen, mot
    # samme baseline_results.json. Svarer serveren noe annet enn motoren,
    # stopper porten her.
    _mcp = subprocess.run(["node", os.path.join(index_dir, "test_mcp.mjs")],
                          capture_output=True, text=True)
    print(_mcp.stdout.rstrip())
    if _mcp.returncode != 0:
        if _mcp.stderr.strip():
            print(_mcp.stderr.rstrip())
        print("MCP-laget FEILET — stopper foer nettleserkjoringen.")
        sys.exit(1)
    print()

    os.chdir(index_dir)
    # v0.837: taket er ANTALL SHARDS, ikke kjernetall — vinke-/klappeshardene
    # (4b, 6b, 6c) er sanntidsventing mot kamera-/lydstrømmer og okkuperer
    # nesten ingen CPU, så seks prosesser på fire kjerner er gevinst, ikke kø.
    # På 1–2 kjerner slås shardene sammen i _shard_fordeling som før.
    workers = os.cpu_count() or 1
    if workers >= 3:
        workers = 6  # antall shards i standardfordelingen
    parallell = (not delkjoring) and (not seriell) and workers >= 2
    if parallell:
        _kjor_parallelt(index_path, baseline, workers)
    else:
        _kjor_serielt(index_path, baseline, grupper, delkjoring)


# ===== KJØRINGSMASKINERI (v0.835) =====
# Full kjøring var 85,7 s målt — hvorav 5,7 s Python og resten JavaScript i ÉN
# seriell nettleserside, der ~62 s bodde i tre av sju grupper (matrisesveipene).
# Gruppene ble delbare i v0.835 (reset fra DEF ved hver gruppestart — målt: 6 av
# 7 grupper var alt grønne i isolasjon, den sjuende var pin-liste-bugen), så en
# full kjøring kan nå være N prosesser med hver sin server+nettleser. Fordelingen
# under er MÅLT, ikke gjettet: g6≈28s, g4≈17s, g7≈17s, resten ≈2-3s hver.
# Output-kontrakten mot CI-en (tester.yml) er uendret og håndheves av at begge
# kjøreveiene deler samme _print_rapport(): linjer på formen «✅/❌ navn: …» og
# en sistelinje «Alle N tester OK.» / «M av N tester feilet.»

def _boot_side(p, index_path):
    """Server + nettleser + lastet side — delt av seriell og parallell vei."""
    class _StilleHandler(http.server.SimpleHTTPRequestHandler):
        # Access-loggen (én linje per GET/404) har alltid gått rett i
        # testrapporten. Serielt var den bare støy; med flere prosesser ville
        # fire servere flettet seg inn i hverandres rapportlinjer. 404-ene den
        # logget er dessuten VILLEDE: /api/* finnes ikke lokalt med vilje, og
        # appen håndterer det stille.
        def log_message(self, *a):
            pass
    httpd = socketserver.TCPServer(("", 0), _StilleHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    browser = p.chromium.launch()
    # locale="nb-NO": den frosne baseline er norsk output, så testmiljøet må
    # være en norsk nettleser. Uten dette ville den nye språk-deteksjonen
    # (v6.26) gjette engelsk i headless Chromium (en-US) og velte baselinen.
    context = browser.new_context(viewport={"width": 390, "height": 844}, timezone_id="Europe/Oslo", locale="nb-NO")
    page = context.new_page()
    page.add_init_script("localStorage.setItem('pizzaUser', JSON.stringify({id:'test',name:'Test'}));")
    # v5.88: fanger opp JS-feil som oppstår ved selve sideinnlastingen — se
    # begrunnelse ved page_loads_without_script_errors nedenfor.
    load_errors = []
    page.on("pageerror", lambda exc: load_errors.append(str(exc)))
    page.on("console", lambda msg: load_errors.append(f"[console.{msg.type}] {msg.text}") if msg.type == "error" and "404" not in msg.text and "Failed to load resource" not in msg.text else None)
    # v0.837: alt eksternt blokkeres (Google Fonts er eneste eksterne ressurs).
    # Målt: goto ventet 13 av boot-fasens 14 sekunder på fonts.googleapis.com i
    # et miljø der den hang til timeout — og i CI var fonten en ekstern
    # avhengighet porten strengt tatt aldri skulle hatt. Testene leser tekst og
    # beregnede farger, aldri glyfer, så fallback-fonten endrer ingenting.
    page.route("**/*", lambda route: route.continue_()
               if route.request.url.startswith("http://localhost")
               else route.abort())
    page.goto(f"http://localhost:{port}/{os.path.basename(index_path)}")
    page.wait_for_timeout(1200)
    page.evaluate("document.getElementById('guide-modal') && (document.getElementById('guide-modal').style.display='none')")
    # v0.655: atferds- og render-testene representerer en bruker som HAR gjort
    # et valg (plan er generert). Uten et valg viser Tidsplan nå et tomt guide-
    # state i stedet for en default-plan. Det tomme staten testes eksplisitt i
    # r46 (som selv veksler flagget), så her setter vi «valgt» globalt.
    page.evaluate("window._planChosen=true")
    return browser, httpd, page, load_errors


def _innlasting_resultat(page, load_errors):
    # v5.88: REELL BUG — en unterminert JS-streng i changelog.js (manglet
    # avsluttende ') brakk parsingen av HELE filen. Siden changelog.js
    # lastes som egen <script src> (v5.61), feilet bare referanser til
    # CHANGELOG — men det inkluderer versjonsvisningen, som skjer tidlig
    # i syncMobControls() og dermed stanset resten av den funksjonen.
    # Resultatet: en app som så nesten blank ut ("kun tittel"), mens alle
    # ANDRE tester fortsatt gikk gjennom — fordi page.evaluate() kaller
    # funksjoner direkte og de fleste ikke rører CHANGELOG i det hele
    # tatt. Denne sjekken laster siden ekte, slik en bruker ville gjort,
    # og krever null JS-feil pluss et faktisk synlig versjonsnummer.
    version_text = page.evaluate("document.getElementById('mob-name-version')?.textContent || ''")
    ok0 = (len(load_errors) == 0) and bool(version_text.strip())
    return [('page_loads_without_script_errors', ok0, {'load_errors': load_errors, 'version_text': version_text})]


def _kjor_scenarier(page, baseline):
    """(navn, diffs) per scenario — diffs=None betyr «ingen frossen baseline»."""
    ut = []
    for sc in SCENARIOS:
        name = sc["name"]
        if name not in baseline:
            ut.append((name, None))
            continue
        actual = run_scenario(page, sc)
        expected = baseline[name]
        diffs = []
        for key in ("recipe", "firstStep", "lastStep", "stepCount", "stepTitles"):
            if actual.get(key) != expected.get(key):
                diffs.append((key, expected.get(key), actual.get(key)))
        ut.append((name, diffs))
    return ut


def _print_rapport(innlasting, scenarier, atferd, render, grupper, delkjoring):
    """ÉN formatterer for begge kjøreveier — da kan de ikke drifte fra
    hverandre, og CI-kontrakten (grep på ^❌ + sistelinja) bor ett sted."""
    failures = []

    def _linjer(seksjon):
        for name, ok, detail in seksjon:
            if ok:
                print(f"✅ {name}: OK")
            else:
                failures.append((name, [("detail", "OK", detail)]))
                print(f"❌ {name}: FEILET — {detail}")

    print("Sideinnlasting:")
    _linjer(innlasting)
    print()
    for name, diffs in scenarier:
        if diffs is None:
            print(f"⚠️  {name}: ingen frossen baseline å sammenligne mot — hopper over")
        elif diffs:
            failures.append((name, diffs))
            print(f"❌ {name}: FEILET")
            for key, exp, act in diffs:
                print(f"    {key}: forventet {exp!r}, fikk {act!r}")
        else:
            print(f"✅ {name}: OK")
    print()
    print("Atferdstester (fra tidligere funnede bugs):")
    if delkjoring:
        # Skal ikke gaa an aa forveksle med en full kjoring. Vi har shippet
        # roedt for mindre. (v0.835: gruppene starter naa fra DEF, saa
        # arv-fella er borte — men delkjoring ser fortsatt ikke feil i
        # grupper som ikke kjores.)
        print(f"\n⚠  DELKJORING — bare gruppe {','.join(map(str, grupper))} av "
              f"{len(_ATFERDSGRUPPER)}.")
        print("   Den ser ikke feil i grupper som ikke kjores. Sjekk alltid")
        print("   en gronn delkjoring mot full kjoring for du stoler paa den.\n")
    behavioral = []
    for nr in sorted(atferd):
        behavioral.extend(atferd[nr])
    _linjer(behavioral)
    print()
    print("Rendringslag (PC + mobil, fryser HTML-utdata):")
    _linjer(render)
    print()
    total = len(innlasting) + len(SCENARIOS) + len(behavioral) + len(render)
    if failures:
        print(f"{len(failures)} av {total} tester feilet.")
        sys.exit(1)
    print(f"Alle {total} tester OK.")
    if delkjoring:
        print(f"⚠  ...men dette var en DELKJORING (gruppe {','.join(map(str, grupper))} "
              f"av {len(_ATFERDSGRUPPER)}). Kjor uten filter for gronn port.")
    sys.exit(0)


def _kjor_serielt(index_path, baseline, grupper, delkjoring):
    with sync_playwright() as p:
        browser, httpd, page, load_errors = _boot_side(p, index_path)
        innlasting = _innlasting_resultat(page, load_errors)
        scenarier = _kjor_scenarier(page, baseline)
        atferd = {}
        for nr in grupper:
            # (nr, 0): segmentene innad kjøres i rekkefølge av
            # run_behavioral_tests, så flat liste per gruppe er kanonisk.
            atferd[(nr, 0)] = run_behavioral_tests(page, [nr])
        render = run_render_layer_tests(page, baseline)
        browser.close()
        httpd.shutdown()
    _print_rapport(innlasting, scenarier, atferd, render, grupper, delkjoring)


def _shard_fordeling(workers):
    """Statisk, MÅLT fordeling på segmentnivå (v0.837). Vinke-/klappesegmentene
    (4b, 6b, 6c og 7a sin wave-del) er sanntidsVENTING mot ekte kamera-/lyd-
    strømmer — de bruker nesten ikke CPU og kan derfor overlappe de regne-tunge
    shardene selv med flere prosesser enn kjerner. Veggen er nå tyngste
    ENKELTTEST (wave_travel, ~15 s — udelelig sanntid), ikke tyngste gruppe.
    Målt per segment: 6b≈16s, 4b≈16s, 7a≈11s, 6c≈10s, FAST≈6s, resten ≈2-4s."""
    shards = [['6b'], ['4b'], ['7a'], ['6c'], ['FAST', '1', '2'], ['3', '5', '4a', '6a', '7b']]
    # Få kjerner: slå sammen bakfra til antallet passer (venting tåler deling).
    while len(shards) > max(1, workers):
        shards[-2] = shards[-2] + shards[-1]
        shards.pop()
    return shards


def _shard_worker(args):
    """Én prosess: egen server, egen nettleser, et utvalg segmenter ('4b', 'FAST').
    Kjøres via fork på Linux — modulen er ferdig importert og forelderen har
    ikke startet playwright, så det er trygt. Returnerer picklebare tupler."""
    index_path, nokler = args
    baseline = load_full_baseline()
    ut = {"innlasting": [], "scenarier": [], "atferd": {}, "render": []}
    med_fastlag = 'FAST' in nokler
    with sync_playwright() as p:
        browser, httpd, page, load_errors = _boot_side(p, index_path)
        if med_fastlag:
            ut["innlasting"] = _innlasting_resultat(page, load_errors)
            ut["scenarier"] = _kjor_scenarier(page, baseline)
        _installer_testhjelpere(page)
        for n in nokler:
            if n == 'FAST':
                continue
            gnr, snr, fn = _SEGMENTER[n]
            res = []
            _kjor_segment(page, fn, res)
            ut["atferd"][(gnr, snr)] = res
        if med_fastlag:
            ut["render"] = run_render_layer_tests(page, baseline)
        browser.close()
        httpd.shutdown()
    return ut


def _kjor_parallelt(index_path, baseline, workers):
    import concurrent.futures
    shards = _shard_fordeling(workers)
    oppgaver = [(index_path, s) for s in shards]
    print(f"Parallellkjøring: {len(shards)} prosesser "
          f"({' | '.join(','.join(s) for s in shards)}).")
    print()
    innlasting, scenarier, atferd, render = [], [], {}, []
    with concurrent.futures.ProcessPoolExecutor(max_workers=len(shards)) as ex:
        for ut in ex.map(_shard_worker, oppgaver):
            innlasting += ut["innlasting"]
            scenarier += ut["scenarier"]
            atferd.update(ut["atferd"])
            render += ut["render"]
    _print_rapport(innlasting, scenarier, atferd, render, [], delkjoring=False)


if __name__ == "__main__":
    main()
