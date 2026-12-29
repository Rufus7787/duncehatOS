#!/usr/bin/env python3
# MIDI SCREEN v4 (MODE -> OTHER -> "MIDI Screen") -> MIDISCR.WAV - schermo remoto via MIDI OUT (2026-10-02).
#   Su TUTTE le pagine manda dalla MIDI OUT (SysEx, manufacturer 0x7D "non commerciale"):
#     01 DISPLAY  F0 7D 01 <seq> <cursore> <32 caratteri 7 bit> F7             (38 B) quando cambia (>= 46 ms), ogni 0,5 s
#                 cursore = posizione+1 del cursore dell'OS (0..31 = riga 1 poi riga 2), 0 = nessuno (v6)
#     02 WAVE     F0 7D 02 <sig> <chunk 0..7> <32 picchi 0..127> F7             (38 B) forma d'onda del sample corrente:
#                 256 colonne = picco |L| / 256 (32 letture per colonna); di nuovo ogni 3 s
#     03 TRIM     F0 7D 03 <sig> <len 5x7> <start 5x7> <end 5x7> F7             (20 B) quando cambia, ogni 0,5 s
#     04 CHOP     F0 7D 04 <sig> <mseq> <parte> <n> <k> <k posizioni 4x7> F7     (9+4k B, k <= 12) tagli pubblicati da un tool
#                 nella "cassetta" B+MBOX_OFF (v5, es. Trans-Chop): n = 0 se nessun tool aperto / altro sample; ogni 3 s
#     05 PLAY     F0 7D 05 <sig> <cnt> <on> <fetta+1, 0 = intero> <start 5x7> <end 5x7> F7   (18 B) ascolto di un tool (v6):
#                 parte appena cambia (senza aspettare il turno): il browser evidenzia la fetta e fa scorrere il cursore
#   sig = numero del sample (cambia quando cambia sample corrente / lunghezza / nome): il ricevitore butta i pezzi vecchi.
#   Un pacchetto al massimo ogni SLOT frame (35 ms), a turno fra i tipi in attesa -> <= ~30% della banda MIDI.
#   riga 1: "MIDI SCREEN ON" (rotella OFF/ON)    riga 2: "SENT 00123 SK 00" = pacchetti mandati / saltati (coda piena)
# MIDI OUT (RE 2026-10-02, os_sdram, HW ok v3): coda TX dell'OS 128 B 0x8848CB78..CBF7, scrittura [0x881C0674], lettura
#   [0x881C0678], svuotata dall'interrupt verso la SCI 0xFFFFFE86. Scriviamo nella coda a interrupt bloccati, solo se c'e'
#   posto per tutto il pacchetto (mai attese: il MIDI clock dell'OS non viene ritardato).
# Sample corrente = *(MGR+8): +4 nome, +0x18 lunghezza (frame), +0x20 start, +0x24 end, PCM L s16 da +0x100.
#   Picchi calcolati 4 colonne per fire (il codice degli addon gira senza cache: pochi accessi per fire).
# TELECOMANDO (v7, MIDI IN): l'interrupt mette i byte ricevuti nella coda RX dell'OS 0x8848CBF8..CC77 (scrittura
#   [0x881C067C]; l'OS legge con [0x881C0680], funzioni 0x884B840A avail / 0x884B8418 get). Noi la LEGGIAMO con un indice
#   nostro (MYRD) senza toccare quello dell'OS. Comandi SysEx dal Mac (id = numero della richiesta, ripetuto nella risposta):
#     10 PING  F0 7D 10 id F7                                  -> F0 7D 11 id ver F7
#     12 PEEK  F0 7D 12 id addr5x7 n(<=32) F7                  -> F0 7D 13 id n <2n nibble> F7
#     14 POKE  F0 7D 14 id addr5x7 n <2n nibble> F7            -> F0 7D 15 id F7
#     16 EVENT F0 7D 16 id type2x7 code2x7 data5x7 F7          -> post_event dell'OS (tasti 2/3, rotella 6, pad 0x38...) -> 17 id
#     1A/1C/1E NOTE_ADD / NOTE_DEL / NOTE_MOVE (v13, duncehat): see the v13 block below (only with the MPC stopped)
#     20 SEQ_OP (v14, duncehat): new / copy / delete a sequence with the OS's own routines (see the v14 block below)
#     22 TRACK_OP (v15, duncehat): mute / solo a track, the MPC's solo switch, page redraw (see the v15 block below)
#     24 USB_OP (v16, duncehat): LOAD page USB mode on / off without pulling the cable (see the v16 block below)
#        v21: also the MPC's own DO IT (12 LEVELS, blinking) ends USB mode on the unit, cable in (see ukey_subs)
#     28 PEEK7 / 2A HASH (v18, duncehat): fast reads (packed7, up to 63 B) + a hash of a memory range (see fast_subs)
#     2C SEQ_DUMP (v19, duncehat): sequence events, each sent as only the bytes that differ from the event before
#   Una risposta alla volta (il Mac aspetta prima di mandare la richiesta dopo); parte appena c'e' posto nella coda TX.
# Display: copia dell'OS LCD_OBJ+0x28 (32 byte: codici CGRAM 0..7, ASCII, >= 0x80 -> 0x7F).
import sys, os, struct
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from pages import PageAddon, ld, st, sti
from mpcmod import EVQ, LCD_SHADOW, LCD_OBJ, SCRATCH_MAGIC, MBOX_OFF, MBOX_MAGIC, MBOX_MAXN, MBOX_PLAY
from upipe import emit_base as upipe_base, U_TXW, U_TXR, U_RXW, U_RXR, U_TX, U_TXSZ, U_RX, U_RXSZ
from mpcmod import VBOX_OFF, VBOX_MAGIC, VBOX_N, V_SEQ, V_LEN, V_VER, V_ALIVE, V_PAY, V_PAYMAX
SIG2 = 0x8B2A3D01                 # seconda firma della scratch del loader (loader.py)

TXQ, TXQ_END, TXWR, TXRD = 0x8848CB78, 0x8848CBF7, 0x881C0674, 0x881C0678
MGR = 0x8848ED30
FRAMES = 0x881C05F0       # contatore frame audio dell'OS (44100/s): orologio vero (i fire sono > 300/s, variabili)
SLOT = 1536               # >= 35 ms tra due pacchetti qualsiasi (v1/v2 su HW: 84 pacchetti/s = MIDI satura)
DGAP = 2048               # display: >= 46 ms tra due invii
KEEP = 22050              # display e trim: reinvio ogni 0,5 s anche senza cambi (per chi si collega dopo)
WKEEP = 3 * 44100         # forma d'onda: reinvio ogni 3 s
NCOL, CPF, RPC = 256, 4, 32   # colonne, colonne calcolate per fire, letture per colonna
PKT_D, PKT_W, PKT_T, PKT_P = 38, 38, 20, 18
LCD_CUR = LCD_OBJ + 4    # s16: cursore dell'OS = indice 0..31 + 1, 0 = spento (flush FUN_a0025d30 -> FUN_a0025ac4)
CPP = 12                  # posizioni per pacchetto CHOP (57 B: ci sta nella coda da 128 col clock)
assert 9 + 4 * CPP <= 64 and max(PKT_D, PKT_W, PKT_T) <= 64     # BUF = 64 byte

pg = PageAddon("midiscr1", open_press=None)
pg.other_menu("MIDI Screen")
pg.far_hend = True                 # v8: codice > 4 KB (helper e handler con salti assoluti)
pg.slot_pool_every = 32            # v21: 160+ slots: a literal pool every 32 start values (pages.py, opt-in)
ONS = pg.choice("MIDI SCREEN ", 0, 0, ["OFF", "ON"], default=1)
CNTL = pg.dlabel(0, 1, 16)
SENT, SKIP, SEQ, LASTF, RR, DISPF, TRIMF, WAVEF = [pg.alloc_slot() for _ in range(8)]
SIG, CBLK, CLEN, CNAME, READY, WSENT = [pg.alloc_slot() for _ in range(6)]
TL, TS, TE, TSIG = [pg.alloc_slot() for _ in range(4)]
pg.defaults[TSIG] = -1
MBSEQ, CPART, CACT, CN, CHOPF = [pg.alloc_slot() for _ in range(5)]   # tagli: seq mandato, parte, invio in corso, n
pg.defaults[MBSEQ] = -1
LASTCUR, PSEQ = pg.alloc_slot(), pg.alloc_slot(default=-1)   # cursore mandato, contatore ascolto mandato
RXQ, RXQ_END, RXWR = 0x8848CBF8, 0x8848CC77, 0x881C067C
VER = 22                  # v22: PARAM_OP also takes the SONG group (6): select song, step, sequence, repeats.  v21: DO IT on the MPC ends USB mode (cable stays in).  v20: PARAM_OP (OS parameter manager get / set: EFFECT mode + unit settings, with the DSP update).  v19: SEQ_DUMP (events as byte differences, ~2.4x fewer bytes than PEEK7).  v18: PEEK7 (packed7 PEEK, 63 B) + HASH (FNV-1a of a range) for fast app loads.  v17: USB_OP writes the USB control register like JJOS (2nd connect works). v16: USB_OP (USB mode on / off without a cable pull).  v15: TRACK_OP (mute / solo / solo switch / redraw with the OS's own routines).  v13 (duncehat fork): NOTE_ADD / NOTE_DEL / NOTE_MOVE, see note_subs (v12: TX copy in pieces)
DIN_CHUNK = 16            # bytes copied per blocked stretch (v11: the whole packet, up to 70 B)
# v8 (2026-10-16) VISTE (docs/PROTOCOL.md §4.2): ogni vista viva della cassetta B+VBOX_OFF (battito < VALIVE) e' mandata
#   quando il suo seq cambia e ogni VKEEP:  F0 7D 30 vista ver seq parte nparti <packed7 di <= VPART_B byte> chk F7
#   packed7 = gruppi di 7 byte: 1 byte coi bit alti (bit j = byte j) + 7 byte coi 7 bit bassi; chk = XOR da 0x30 in poi & 0x7F.
#   Se il seq cambia a meta' invio si riparte dalla parte 0. CAPS: F0 7D 18 id .. F7 -> F0 7D 19 id 1 n <n x (vista, ver)> chk F7
VPART_B, VKEEP, VALIVE = 40, 2 * 44100, 2 * 44100
# v9 (2026-10-16) USB: se l'add-on USB MIDI ha la porta (pipe sdk/upipe.py viva), ogni pacchetto mandato alla MIDI OUT va
#   anche nella coda TX della pipe (stesso ritmo), e i byte della coda RX (dal telefono/computer) passano dallo stesso
#   decodificatore del MIDI IN: telecomando e CAPS funzionano anche via USB. Un solo cavo USB, niente interfaccia MIDI.
VACT, VCUR, VNEXT, VSEQ, VPART, VNPS, VREF = [pg.alloc_slot() for _ in range(7)]
VSENT = [pg.alloc_slot() for _ in range(VBOX_N)][0]   # seq mandato per vista (-1 = da mandare; VREF = 0 -> tutto a -1)
for _s in [VACT, VCUR, VNEXT, VSEQ, VPART, VNPS, VREF] + [VSENT + 4 * i for i in range(VBOX_N)]:
    del pg.defaults[_s]                                       # gia' a 0 (init_scratch): niente codice d'avvio in piu'
MYRD, RXST, RXN, REPLEN = [pg.alloc_slot() for _ in range(4)]
# v10 (2026-10-17, test_session: 22 risposte PEEK perse su 78 con l'app via USB): la risposta va SOLO alla porta da cui e'
#   arrivata la domanda (RXSRC/REPSRC: 0 = MIDI IN DIN, 1 = USB); con la pipe USB viva i pacchetti dello schermo vanno
#   SOLO su USB (prima: prima la DIN da 128 B a 3125 B/s e su USB solo se la DIN li aveva presi). Con una risposta in
#   attesa non si leggono altri comandi (restano in coda: prima venivano letti e buttati -> l'app ripeteva = traffico).
RXSRC, REPSRC = pg.alloc_slot(), pg.alloc_slot()
RXBUF = [pg.alloc_slot() for _ in range(20)][0]        # SysEx ricevuto (80 byte, senza F0/F7)
REPBUF = [pg.alloc_slot() for _ in range(20)][0]       # risposta da mandare (80 byte)
RXMAX = 80
from mpcmod import EVQ as _EVQ, OS_POST_EVENT
# v11 (2026-10-17, PIANO.md 3.1) VISTE DI SISTEMA: MIDI Screen pubblica lui lo stato che l'app leggeva con PEEK (indirizzi
#   dell'OS nell'app, traffico continuo) come viste normali della cassetta (CAPS le elenca, stesso invio):
#   7 PADS v1 = program u16 + 48 x nome16 (layer 0, se vuoto layer 1)             ogni 64 fire (16: le fette "LOOP S1/S2" restano distinte)
#   10 MIX v1 = program u16, banco, 48 x livello (pad +0x8F, 0..100)               ogni 8 fire
#   11 MEM v1 = usati u32, totali u32, n sample u16, frame del corrente u32, nome16 del corrente   ogni 256 fire
#   AZIONE (docs/PROTOCOL.md 4.3) F0 7D 40 id vista azione arg5x7 chk F7 -> F0 7D 41 id esito chk F7:
#   vista 10 azione 0x10 = livello di un pad, arg = livello | pad << 7 | program << 13: eseguita SOLO se il program e'
#   ancora quello (esito 3 se no), pad < 48, livello <= 100. Esito 1 = vista/azione che MIDI Screen non conosce.
from view import View, VIEW_PADS, VIEW_MIX, VIEW_MEM
PROG_BASE, PROG_IDX, PROG_STRIDE, PAD_OFF, PAD_SIZE, LEVEL, BANKOBJ = 0x8837B5AC, 0x8847C0E2, 0x1F98, 0x18, 0xA4, 0x8F, 0x8849C98C
NPAD, NAME8 = 48, 16                                  # (nome intero come sul display)
PADS_LEN, MIX_LEN, MEM_LEN = 2 + NPAD * NAME8, 3 + NPAD, 30
SYSC = pg.alloc_slot()
SUBF = pg.alloc_slot()                                 # frame dell'ultimo CAPS: viste di sistema solo con un'app collegata
SUB_FR = 10 * 44100                                    # (CAPS negli ultimi 10 s; l'app lo rimanda ogni ~4 s)
PADB = [pg.alloc_slot() for _ in range((PADS_LEN + 3) // 4)][0]
MIXB = [pg.alloc_slot() for _ in range((MIX_LEN + 3) // 4)][0]
MEMB = [pg.alloc_slot() for _ in range((MEM_LEN + 3) // 4)][0]
vpads, vmix, vmem = View(VIEW_PADS, 1), View(VIEW_MIX, 1), View(VIEW_MEM, 1)
for _s in [SYSC, SUBF] + list(range(PADB, MEMB + MEM_LEN + 3 & ~3, 4)):
    pg.defaults.pop(_s, None)                                  # gia' a 0 (init_scratch): niente codice d'avvio in piu'
LAST = [pg.alloc_slot() for _ in range(8)][0]          # ultimo display mandato (32 byte)
BUF = [pg.alloc_slot() for _ in range(16)][0]          # pacchetto in costruzione (64 byte: CHOP fino a 57)
PEAKS = [pg.alloc_slot() for _ in range(NCOL // 4)][0]
# v13 (duncehat, 2026-12-15) NOTES: add / remove / move one event of the CURRENT sequence, only while the MPC is stopped.
#   Same memory moves as Grid Seq (wav_grid.py gd_insert / gd_remove, proven on HW). Every request carries the
#   sequence block address the app read, a chk (XOR of the bytes from cmd on, & 0x7F) and, for DEL/MOVE, the 16 bytes
#   the app expects at that event: anything different -> nothing is written.
#     1A NOTE_ADD  F0 7D 1A id seq5x7 <event 32 nibbles> chk F7                 insert before the first event with a
#                                                                                 later tick (equal ticks: after them)
#     1C NOTE_DEL  F0 7D 1C id seq5x7 idx3x7 <expected 32 nibbles> chk F7       remove event idx
#     1E NOTE_MOVE F0 7D 1E id seq5x7 idx3x7 <expected 32 nibbles> tick5x7 chk F7  give event idx a new tick and put it
#                                                                                 where that tick belongs (only the
#                                                                                 events in between move; block size same)
#   reply F0 7D cmd+1 id status idx3x7 chk F7: status 0 ok (idx = where the event is now), 1 seq is not the current
#   sequence, 2 arena full, 3 bad request (length, chk, idx, tick >= end of sequence), 4 event != expected, 5 playing
#   (PLAY LED on). Play pointer 0x8847CBD0 follows the shifted events. Interrupts are blocked while memory moves:
#   fine while stopped (an ADD/DEL shifts everything up to the end of the arena: see the test for the count).
CURSEQ, PLAYPTR = 0x8847CBC8, 0x8847CBD0
EV_OFF, BARS_OFF, BART_OFF, EV_END = 0x1C10, 0x1C, 0x30, 0x7FFFFFFF
ARENA_LO, ARENA_HI = 0x881DB59C, 0x881DB59C + 0x1A0000
INPUT_OBJ = 0x88483FDC
LED_MASK0, LED_PLAY_ON = INPUT_OBJ + 0xB5, INPUT_OBJ + 0xB8 + 3     # PLAY = LED 9: mask[9 % 3], on-byte[9 // 3]
NOTE_ADD, NOTE_DEL, NOTE_MOVE = 0x1A, 0x1C, 0x1E
NOTE_LEN = {NOTE_ADD: 41, NOTE_DEL: 44, NOTE_MOVE: 49}             # RXN (7D cmd id ... chk)
ST_OK, ST_SEQ, ST_FULL, ST_BAD, ST_DIFF, ST_PLAY = range(6)
EVB = [pg.alloc_slot() for _ in range(4)][0]           # the 16 event bytes of a NOTE request, decoded from nibbles
for _s in range(EVB, EVB + 16, 4): pg.defaults.pop(_s, None)

# v14 (duncehat, 2026-12-17) SEQUENCES: new / copy / delete a whole sequence, only while the MPC is stopped, by calling
#   the OS's own routines (firmware RE: docs in the duncehatOS project, seqops-findings-2026-12-17). Fixed addresses only:
#   no request can make MIDI Screen call anything else.
#     20 SEQ_OP F0 7D 20 id op a b sel chk F7     op 1 NEW a, 2 COPY a -> b (b must be unused), 0x12 COPY a -> b
#                                                 (b may be used: the OS deletes it first), 3 DELETE a.
#                                                 sel = the sequence the MPC is on afterwards (always selected again:
#                                                 blocks move in memory and the OS's pointers must follow).
#   reply F0 7D 21 id status cur chk F7: status 0 ok, 2 memory full, 3 bad request (length, chk, number not 1..99,
#   copy onto itself, user-default image not 0x1C20 bytes), 5 playing/recording, 6 number already used, 7 sequence is
#   empty (unused); cur = the MPC's current sequence afterwards. Like the MPC's own DO IT, copy and delete first drop the
#   OS's hidden sequences 100 and 101 (overdub undo). Memory moves run with interrupts ON (OS lock counter only).
SEQ_OP, SEQ_LEN = 0x20, 8                                          # RXN = 7D 20 id op a b sel chk
OP_NEW, OP_COPY, OP_DEL, OP_COPY_OVER = 1, 2, 3, 0x12
ST_USED, ST_EMPTY = 6, 7
SQ_BASE, SQ_STATE, SQ_CURNUM = 0x881D3218, 0x8847CB90, 0x881D3B86  # sequence object, play state (1/2 = play/rec), number
SQ_TEMPLATE, SQ_NEWSIZE, SQ_DUMMY = 0x881D6DD8, 0x1C20, 0x881D51B8 # user-default image (+0 = its size), "(unused)"
OS_SQ_FIND, OS_SQ_FREE, OS_SQ_NEW = 0x884B05CC, 0x884B06AC, 0x884B1A88
OS_SQ_COPY, OS_SQ_DEL, OS_SQ_SELECT = 0x884B0754, 0x884B0C38, 0x884B0710
OS_GUI, OS_REDRAW, OS_POPUP = 0x884BF79C, 0x884E6E38, 0x884CD396

def call(m, lbl): m.a.movl_pool(lbl, 2); m.a.jsr(2); m.a.nop()

def sys_subs(m):
    """v11: ms_sys (viste di sistema) e ms_act (azione 0x40, continua il dispatcher di ms_cmd: r10 = risposta)"""
    a = m.a
    def prog_base(r_prog, r_out):                                       # r_out = primo pad del program r_prog (usa r0, r1)
        m.imm32(PROG_STRIDE, 1); a.mov_rm_rn(r_prog, 0); a.mul_l(1, 0); a.sts_macl(r_out)
        m.imm32(PROG_BASE + PAD_OFF, 1); a.add_rr(1, r_out)
    a.deflabel('ms_sys'); a.stsl_pr(); sx = m.newlabel('sx')
    ld(m, SUBF, 0); a.tst_rr(0, 0); m.bt_far(sx)                                         # nessuna app ha chiesto CAPS
    m.imm32(FRAMES, 1); a.movl_ld(1, 1); a.sub(0, 1); m.imm32(SUB_FR, 2); a.cmphi(2, 1); m.bt_far(sx)
    ld(m, SYSC, 8); a.add_imm(1, 8); st(m, 8, SYSC)
    m.imm32(PROG_IDX, 1); a.movw_ld(1, 9); a.extu_w(9, 9); a.mov_imm(127, 0); a.cmphi(0, 9); m.bt_far(sx)   # program assurdo
    # MIX ogni 8 fire
    a.mov_rm_rn(8, 0); a.and_imm(7); a.tst_rr(0, 0); nmx = m.newlabel('nmx'); m.bf_far(nmx)
    m.imm32(MIXB, 4); a.mov_rm_rn(9, 0); a.movb_st(0, 4)
    a.mov_rm_rn(4, 7); a.add_imm(1, 7); a.mov_rm_rn(9, 0); a.shlr8(0); a.movb_st(0, 7); a.add_imm(1, 7)
    m.imm32(BANKOBJ, 1); a.movb_ld(1, 0); a.and_imm(3); a.movb_st(0, 7); a.add_imm(1, 7)
    m.pool_jump()
    prog_base(9, 5); m.imm32(LEVEL, 0); a.add_rr(0, 5); m.imm32(PAD_SIZE, 6); a.mov_imm(NPAD, 3)
    mxl = m.newlabel('mxl'); a.deflabel(mxl); a.movb_ld(5, 0); a.movb_st(0, 7); a.add_imm(1, 7); a.add_rr(6, 5); a.dt(3); a.bf_lbl(mxl)
    vmix.publish(m, MIXB, MIX_LEN)
    a.deflabel(nmx); m.pool_jump()
    # PADS ogni 64 fire (al passo 1)
    ld(m, SYSC, 0); a.and_imm(63)
    a.mov_imm(1, 1); a.cmpeq(1, 0); npd = m.newlabel('npd'); m.bf_far(npd)
    m.imm32(PROG_IDX, 1); a.movw_ld(1, 9); a.extu_w(9, 9)
    m.imm32(PADB, 7); a.mov_rm_rn(9, 0); a.movb_st(0, 7); a.add_imm(1, 7); a.shlr8(0); a.movb_st(0, 7); a.add_imm(1, 7)
    prog_base(9, 5); a.mov_imm(NPAD, 3)
    m.pool_jump()
    pdl = m.newlabel('pdl'); a.deflabel(pdl)
    a.mov_rm_rn(5, 4); a.movb_ld(4, 0); a.tst_rr(0, 0); pl0 = m.newlabel('pl0'); a.bf_lbl(pl0); a.add_imm(0x18, 4)   # layer 0 vuoto -> layer 1
    a.deflabel(pl0); a.mov_imm(NAME8, 2); a.mov_imm(0, 6)                                  # r6 = 1 dopo il primo 0
    pcl = m.newlabel('pcl'); pcz = m.newlabel('pcz'); pcw = m.newlabel('pcw'); a.deflabel(pcl)
    a.tst_rr(6, 6); a.bf_lbl(pcz); a.movb_ld(4, 0); a.add_imm(1, 4); a.tst_rr(0, 0); a.bf_lbl(pcw); a.mov_imm(1, 6)
    a.deflabel(pcz); a.mov_imm(0, 0)
    a.deflabel(pcw); a.movb_st(0, 7); a.add_imm(1, 7); a.dt(2); a.bf_lbl(pcl)
    m.imm32(PAD_SIZE, 0); a.add_rr(0, 5); a.dt(3); a.bf_lbl(pdl)
    vpads.publish(m, PADB, PADS_LEN)
    a.deflabel(npd); m.pool_jump()
    # MEM ogni 256 fire (al passo 2): percorre la lista sample (blocchi plausibili, max 4096)
    ld(m, SYSC, 0); a.and_imm(0xFF); a.mov_imm(2, 1); a.cmpeq(1, 0); nme = m.newlabel('nme'); m.bf_far(nme)
    m.imm32(MGR, 1); a.movl_ld(1, 4); a.movl_ld_disp(1, 4, 5); a.mov_rm_rn(4, 6); m.imm32(4096, 3); a.mov_imm(0, 7)
    mwl = m.newlabel('mwl'); mwe = m.newlabel('mwe'); a.deflabel(mwl)
    a.cmphs(5, 6); a.bt_lbl(mwe); a.movl_ld(6, 0); m.imm32(0x100, 1); a.cmphs(1, 0); a.bf_lbl(mwe)
    a.mov_rm_rn(0, 1); a.and_imm(3); a.tst_rr(0, 0); a.bf_lbl(mwe); a.add_rr(1, 6); a.add_imm(1, 7); a.dt(3); a.bf_lbl(mwl)
    a.deflabel(mwe)
    m.pool_jump()
    m.imm32(MEMB, 2); a.mov_rm_rn(6, 0); a.sub(4, 0); a.movl_st(0, 2)                     # usati
    a.mov_rm_rn(5, 0); a.sub(4, 0); a.movl_st_disp(0, 4, 2)                                 # totali
    a.mov_rm_rn(2, 1); a.add_imm(8, 1); a.mov_rm_rn(7, 0); a.movb_st(0, 1); a.add_imm(1, 1); a.shlr8(0); a.movb_st(0, 1)
    m.imm32(MGR + 8, 1); a.movl_ld(1, 4); a.mov_imm(0, 0); a.tst_rr(4, 4); mnc = m.newlabel('mnc'); a.bt_lbl(mnc); a.movl_ld_disp(4, 0x18, 0)
    a.deflabel(mnc); m.pool_jump(); a.mov_rm_rn(2, 1); a.add_imm(10, 1)
    for k in range(4): a.movb_st(0, 1); a.add_imm(1, 1); a.shlr8(0)
    a.mov_imm(16, 3); a.tst_rr(4, 4); mnz = m.newlabel('mnz'); mnl = m.newlabel('mnl'); mnd = m.newlabel('mnd'); a.bt_lbl(mnz)
    a.add_imm(4, 4)
    a.deflabel(mnl); a.movb_ld(4, 0); a.add_imm(1, 4); a.movb_st(0, 1); a.add_imm(1, 1); a.dt(3); a.bf_lbl(mnl); a.bra_lbl(mnd); a.nop()
    a.deflabel(mnz); a.mov_imm(0, 0)
    mzl = m.newlabel('mzl'); a.deflabel(mzl); a.movb_st(0, 1); a.add_imm(1, 1); a.dt(3); a.bf_lbl(mzl)
    a.deflabel(mnd)
    vmem.publish(m, MEMB, MEM_LEN)
    a.deflabel(nme); m.pool_jump()
    a.deflabel(sx); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    vmix.emit_subs(m); vpads.emit_subs(m); vmem.emit_subs(m)
    # ---- ms_act: azione 0x40 (r10 = dove scrivere la risposta, dopo F0 7D 41 id). Torna al chk comune di ms_cmd ----
    a.deflabel('ms_act')
    ld(m, RXN, 0); a.mov_imm(10, 1); a.cmpge(1, 0); arj = m.newlabel('arj'); anv = m.newlabel('anv'); aok = m.newlabel('aok'); m.bf_far(arj)
    m.imm32(RXBUF + 3, 1); a.movb_ld(1, 2); a.extu_b(2, 2); a.mov_imm(VIEW_MIX, 0); a.cmpeq(0, 2); m.bf_far(anv)
    m.imm32(RXBUF + 4, 1); a.movb_ld(1, 2); a.extu_b(2, 2); a.mov_imm(0x10, 0); a.cmpeq(0, 2); m.bf_far(anv)
    a.mov_imm(0, 0)
    for i in reversed(range(5)):
        a.shll2(0); a.shll2(0); a.shll2(0); a.shll(0); m.imm32(RXBUF + 5 + i, 1); a.movb_ld(1, 2); a.extu_b(2, 2); a.or_rr(2, 0)
    m.pool_jump()
    a.mov_rm_rn(0, 11)
    a.and_imm(0x7F); a.mov_rm_rn(0, 3)                                                    # r3 = livello
    a.mov_rm_rn(11, 0); a.shlr2(0); a.shlr2(0); a.shlr2(0); a.shlr(0); a.and_imm(0x3F); a.mov_rm_rn(0, 4)   # r4 = pad
    a.mov_rm_rn(11, 0); a.shlr8(0); a.shlr2(0); a.shlr2(0); a.shlr(0); a.mov_rm_rn(0, 5)  # r5 = program
    a.mov_imm(100, 0); a.cmphs(3, 0); m.bf_far(arj)
    a.mov_imm(NPAD, 0); a.cmphs(0, 4); m.bt_far(arj)
    m.imm32(PROG_IDX, 1); a.movw_ld(1, 0); a.extu_w(0, 0); a.cmpeq(5, 0); m.bf_far(arj)
    m.pool_jump()
    m.imm32(PROG_STRIDE, 1); a.mov_rm_rn(5, 0); a.mul_l(1, 0); a.sts_macl(6)
    m.imm32(PAD_SIZE, 1); a.mov_rm_rn(4, 0); a.mul_l(1, 0); a.sts_macl(7); a.add_rr(7, 6)
    m.imm32(PROG_BASE + PAD_OFF + LEVEL, 1); a.add_rr(1, 6); a.movb_st(3, 6)
    a.mov_imm(0, 0); a.bra_lbl(aok); a.nop()
    a.deflabel(arj); a.mov_imm(3, 0); a.bra_lbl(aok); a.nop()
    a.deflabel(anv); a.mov_imm(1, 0)
    a.deflabel(aok); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

def note_subs(m):
    """v13: ms_note = NOTE_ADD / NOTE_DEL / NOTE_MOVE (continues ms_cmd's dispatcher: r10 = reply, after F0 7D cmd+1 id).
    Free here: r0-r9, r11-r14 (the caller of ms_cmd saved r8, r9, r11). Ends at ms_chk like ms_act."""
    a = m.a
    def rx_v(off, nb, rd):                                       # rd = 7-bit number from RXBUF+off (LSB first); r0-r2
        a.mov_imm(0, 0)
        for i in reversed(range(nb)):
            a.shll2(0); a.shll2(0); a.shll2(0); a.shll(0); m.imm32(RXBUF + off + i, 1); a.movb_ld(1, 2); a.extu_b(2, 2); a.or_rr(2, 0)
        if rd: a.mov_rm_rn(0, rd)
    def block_irq(): a.stc_sr(13); a.mov_rm_rn(13, 0); a.or_imm(0xF0); a.ldc_sr(0)      # old SR in r13
    def arena_end(fail):                                         # r5 = the size-0 block that ends the arena; r0, r3
        m.imm32(ARENA_LO, 5); m.imm32(ARENA_HI, 3)
        el = m.newlabel('nel'); ee = m.newlabel('nee'); a.deflabel(el)
        a.movl_ld(5, 0); a.tst_rr(0, 0); a.bt_lbl(ee); a.add_rr(0, 5); a.cmphs(3, 5); a.bf_lbl(el)
        a.bra_lbl(fail); a.nop()
        a.deflabel(ee)
    def put_evb():                                               # 16 bytes EVB -> r5; r0, r1
        m.imm32(EVB, 1)
        for k in range(0, 16, 4): a.movl_ld_disp(1, k, 0); a.movl_st_disp(0, k, 5)
    e_bad, e_seq, e_full, e_diff, e_play, rep_ = [m.newlabel(x) for x in ('nbad', 'nseq', 'nful', 'ndif', 'nply', 'nrep')]
    n_add, n_dm, n_mv = m.newlabel('nadd'), m.newlabel('ndm'), m.newlabel('nmv')

    a.deflabel('ms_note')
    a.mov_imm(0, 9)                                                                       # r9 = idx for the reply
    k1 = m.newlabel('nk'); k2 = m.newlabel('nk')
    a.mov_imm(NOTE_LEN[NOTE_ADD], 6); a.mov_imm(8, 5); a.mov_imm(NOTE_ADD, 0); a.cmpeq(0, 13); a.bt_lbl(k1)
    a.mov_imm(NOTE_LEN[NOTE_DEL], 6); a.mov_imm(11, 5); a.mov_imm(NOTE_DEL, 0); a.cmpeq(0, 13); a.bt_lbl(k1)
    a.mov_imm(NOTE_LEN[NOTE_MOVE], 6)
    a.deflabel(k1)                                                                        # r6 = length, r5 = nibbles at
    ld(m, RXN, 0); a.cmpeq(6, 0); m.bf_far(e_bad)
    m.imm32(RXBUF + 1, 1); m.imm32(RXBUF - 1, 2); a.add_rr(6, 2); a.mov_imm(0, 3)         # chk = XOR RXBUF[1 .. L-2]
    cl = m.newlabel('ncl'); ce = m.newlabel('nce'); a.deflabel(cl); a.cmpeq(2, 1); a.bt_lbl(ce)
    a.movb_ld(1, 0); a.extu_b(0, 0); a.xor_rr(0, 3); a.add_imm(1, 1); a.bra_lbl(cl); a.nop()
    a.deflabel(ce); a.movb_ld(2, 4); a.extu_b(4, 4); a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.cmpeq(4, 0); m.bf_far(e_bad)
    m.imm32(LED_MASK0, 1); a.movb_ld(1, 0); m.imm32(LED_PLAY_ON, 1); a.movb_ld(1, 2); a.and_rr(2, 0); a.extu_b(0, 0)
    a.tst_rr(0, 0); m.bf_far(e_play)                                                      # PLAY LED on: refuse
    m.pool_jump()
    rx_v(3, 5, 8)                                                                         # r8 = sequence block
    m.imm32(CURSEQ, 1); a.movl_ld(1, 0); a.cmpeq(8, 0); m.bf_far(e_seq)
    m.imm32(ARENA_LO, 1); a.cmphs(1, 8); m.bf_far(e_seq); m.imm32(ARENA_HI, 1); a.cmphs(1, 8); m.bt_far(e_seq)
    m.imm32(RXBUF, 3); a.add_rr(5, 3); m.imm32(EVB, 4); a.mov_imm(16, 7)                  # nibbles -> EVB
    dl = m.newlabel('ndl'); a.deflabel(dl)
    a.movb_ld(3, 0); a.add_imm(1, 3); a.shll2(0); a.shll2(0); a.movb_ld(3, 1); a.add_imm(1, 3); a.or_rr(1, 0)
    a.movb_st(0, 4); a.add_imm(1, 4); a.dt(7); a.bf_lbl(dl)
    a.mov_rm_rn(8, 1); a.add_imm(BARS_OFF, 1); a.movw_ld(1, 0); a.extu_w(0, 0)            # r6 = end tick of the sequence
    a.shll2(0); a.add_rr(8, 0); a.add_imm(BART_OFF, 0); a.movl_ld(0, 6); m.imm32(0xFFFFFF, 1); a.and_rr(1, 6)
    m.imm32(EV_OFF, 7); a.add_rr(8, 7)                                                    # r7 = first event
    a.mov_imm(NOTE_ADD, 0); a.cmpeq(0, 13); m.bf_far(n_dm)
    m.pool_jump()

    # ---- ADD ----
    a.deflabel(n_add)
    m.imm32(EVB, 1); a.movl_ld(1, 12); a.cmphs(6, 12); m.bt_far(e_bad)                   # r12 = tick (< end tick)
    arena_end(e_full)
    a.mov_rm_rn(5, 0); a.add_imm(20, 0); m.imm32(ARENA_HI, 1); a.cmphs(1, 0); m.bt_far(e_full)
    a.mov_rm_rn(7, 11); m.imm32(EV_END, 4)                                                # r11 = insert here
    pl = m.newlabel('npl'); px = m.newlabel('npx'); a.deflabel(pl)
    a.movl_ld(11, 0); a.cmpeq(4, 0); a.bt_lbl(px); a.cmpgt(12, 0); a.bt_lbl(px); a.add_imm(16, 11); a.bra_lbl(pl); a.nop()
    a.deflabel(px)
    a.mov_rm_rn(11, 9); a.sub(7, 9); a.shlr2(9); a.shlr2(9)                               # idx
    a.mov_rm_rn(5, 6)                                                                     # (r6 no longer needed)
    block_irq()
    a.mov_rm_rn(6, 1); a.add_imm(4, 1); a.mov_rm_rn(1, 2); a.add_imm(16, 2)              # move [r11, end+4) up 16
    ml = m.newlabel('nml'); mx = m.newlabel('nmx'); a.deflabel(ml)
    a.cmphs(1, 11); a.bt_lbl(mx); a.add_imm(-4, 1); a.add_imm(-4, 2); a.movl_ld(1, 0); a.movl_st(0, 2); a.bra_lbl(ml); a.nop()
    a.deflabel(mx)
    a.mov_rm_rn(11, 5); put_evb()
    a.movl_ld(8, 0); a.add_imm(16, 0); a.movl_st(0, 8)                                    # block size += 16
    m.imm32(PLAYPTR, 1); a.movl_ld(1, 0); a.cmphs(11, 0); pp = m.newlabel('npp'); a.bf_lbl(pp); a.add_imm(16, 0); a.movl_st(0, 1)
    a.deflabel(pp); a.ldc_sr(13)
    a.mov_imm(ST_OK, 14); a.bra_lbl(rep_); a.nop()
    m.pool_jump()

    # ---- DEL / MOVE: idx, then the event must still be what the app saw ----
    a.deflabel(n_dm)
    rx_v(8, 3, 9)
    a.movl_ld(8, 0); m.imm32(EV_OFF, 1); a.sub(1, 0); a.shlr2(0); a.shlr2(0); a.add_imm(-1, 0)   # events (without END)
    a.cmphs(0, 9); m.bt_far(e_bad)
    a.mov_rm_rn(9, 11); a.shll2(11); a.shll2(11); a.add_rr(7, 11)                         # r11 = event idx
    m.imm32(EVB, 1)
    for k in range(0, 16, 4): a.movl_ld_disp(1, k, 0); a.movl_ld_disp(11, k, 2); a.cmpeq(2, 0); m.bf_far(e_diff)
    a.mov_imm(NOTE_DEL, 0); a.cmpeq(0, 13); m.bf_far(n_mv)
    m.pool_jump()
    arena_end(e_bad)
    block_irq()
    a.mov_rm_rn(11, 2); a.mov_rm_rn(11, 1); a.add_imm(16, 1); a.mov_rm_rn(5, 3); a.add_imm(4, 3)   # move (idx, end+4) down
    rl = m.newlabel('nrl'); rx = m.newlabel('nrx'); a.deflabel(rl)
    a.cmphs(3, 1); a.bt_lbl(rx); a.movl_ld(1, 0); a.movl_st(0, 2); a.add_imm(4, 1); a.add_imm(4, 2); a.bra_lbl(rl); a.nop()
    a.deflabel(rx)
    a.movl_ld(8, 0); a.add_imm(-16, 0); a.movl_st(0, 8)
    m.imm32(PLAYPTR, 1); a.movl_ld(1, 0); a.cmphi(11, 0); rp = m.newlabel('nrp'); a.bf_lbl(rp); a.add_imm(-16, 0); a.movl_st(0, 1)
    a.deflabel(rp); a.ldc_sr(13)
    a.mov_imm(ST_OK, 14); a.bra_lbl(rep_); a.nop()
    m.pool_jump()

    # ---- MOVE: new tick, new place among the other events ----
    a.deflabel(n_mv)
    rx_v(43, 5, 12); a.cmphs(6, 12); m.bt_far(e_bad)
    a.mov_rm_rn(7, 1); a.mov_imm(0, 4); m.imm32(EV_END, 3)                                # r4 = new idx
    sl = m.newlabel('nsl'); sn = m.newlabel('nsn'); sx = m.newlabel('nsx'); a.deflabel(sl)
    a.cmpeq(11, 1); a.bt_lbl(sn)
    a.movl_ld(1, 0); a.cmpeq(3, 0); a.bt_lbl(sx); a.cmpgt(12, 0); a.bt_lbl(sx); a.add_imm(1, 4)
    a.deflabel(sn); a.add_imm(16, 1); a.bra_lbl(sl); a.nop()
    a.deflabel(sx)
    a.mov_rm_rn(4, 5); a.shll2(5); a.shll2(5); a.add_rr(7, 5)                             # r5 = new place
    m.imm32(EVB, 1); a.movl_st(12, 1)                                                     # event with its new tick
    block_irq()
    later = m.newlabel('nlt'); wr = m.newlabel('nwr')
    a.cmphi(11, 5); a.bt_lbl(later); a.cmpeq(11, 5); a.bt_lbl(wr)
    a.mov_rm_rn(11, 1); a.mov_rm_rn(11, 2); a.add_imm(16, 2)                              # earlier: [new, old) up 16
    el2 = m.newlabel('nel2'); ee2 = m.newlabel('nee2'); a.deflabel(el2)
    a.cmphi(5, 1); a.bf_lbl(ee2); a.add_imm(-4, 1); a.add_imm(-4, 2); a.movl_ld(1, 0); a.movl_st(0, 2); a.bra_lbl(el2); a.nop()
    a.deflabel(ee2)
    m.imm32(PLAYPTR, 3); a.movl_ld(3, 0); a.cmphs(5, 0); a.bf_lbl(wr); a.cmphs(0, 11); a.bf_lbl(wr)   # new <= P <= old
    a.add_imm(16, 0); a.movl_st(0, 3); a.bra_lbl(wr); a.nop()
    a.deflabel(later)
    a.mov_rm_rn(11, 2); a.mov_rm_rn(11, 1); a.add_imm(16, 1)                              # later: (old, new] down 16
    ll = m.newlabel('nll'); lx = m.newlabel('nlx'); a.deflabel(ll)
    a.cmphi(2, 5); a.bf_lbl(lx); a.movl_ld(1, 0); a.movl_st(0, 2); a.add_imm(4, 1); a.add_imm(4, 2); a.bra_lbl(ll); a.nop()
    a.deflabel(lx)
    m.imm32(PLAYPTR, 3); a.movl_ld(3, 0); a.cmphi(11, 0); a.bf_lbl(wr); a.cmphs(0, 5); a.bf_lbl(wr)   # old < P <= new
    a.add_imm(-16, 0); a.movl_st(0, 3)
    a.deflabel(wr); put_evb(); a.ldc_sr(13)
    a.mov_rm_rn(4, 9); a.mov_imm(ST_OK, 14); a.bra_lbl(rep_); a.nop()
    m.pool_jump()

    for lbl, st_ in ((e_bad, ST_BAD), (e_seq, ST_SEQ), (e_full, ST_FULL), (e_diff, ST_DIFF), (e_play, ST_PLAY)):
        a.deflabel(lbl); a.mov_imm(st_, 14); a.bra_lbl(rep_); a.nop()
    a.deflabel(rep_)
    a.movb_st(14, 10); a.add_imm(1, 10)
    a.mov_rm_rn(9, 1)
    for _ in range(3):
        a.mov_rm_rn(1, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10); a.shlr2(1); a.shlr2(1); a.shlr2(1); a.shlr(1)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

def seq_subs(m):
    """v14: ms_seq = SEQ_OP (continues ms_cmd's dispatcher: r10 = reply, after F0 7D 21 id). OS calls keep r8-r14
    (SH C rules), so: r8 = a, r9 = b, r11 = op, r12 = sel, r13 = source size, r14 = status. Ends at ms_chk."""
    a = m.a
    e_bad, e_play, e_used, e_empty, e_full = [m.newlabel(x) for x in ('sbad', 'sply', 'suse', 'semp', 'sful')]
    sel_, rep_ = m.newlabel('ssel'), m.newlabel('srep')
    s_new, s_del, s_cpy = m.newlabel('snew'), m.newlabel('sdel'), m.newlabel('scpy')
    def os_call(addr): m.imm32(addr, 2); a.jsr(2); a.nop()
    def rxb(off, rd): m.imm32(RXBUF + off, 1); a.movb_ld(1, rd); a.extu_b(rd, rd)
    def find(rn):                                                # r0 = block of sequence rn, r1 = its number (0 = unused)
        m.imm32(SQ_BASE, 4); a.mov_rm_rn(rn, 5); os_call(OS_SQ_FIND)
        a.mov_rm_rn(0, 1); a.add_imm(0x15, 1); a.movb_ld(1, 1); a.extu_b(1, 1)
    def num_ok(rn):                                              # 1 <= rn <= 99, else bad
        a.mov_imm(1, 0); a.cmphs(0, rn); m.bf_far(e_bad); a.mov_imm(99, 0); a.cmphi(0, rn); m.bt_far(e_bad)
    def delete(n): m.imm32(SQ_BASE, 4); a.mov_imm(n, 5); os_call(OS_SQ_DEL)

    a.deflabel('ms_seq')
    ld(m, RXN, 0); a.mov_imm(SEQ_LEN, 1); a.cmpeq(1, 0); m.bf_far(e_bad)
    m.imm32(RXBUF + 1, 1); a.mov_imm(0, 3); a.mov_imm(SEQ_LEN - 2, 4)                 # chk = XOR RXBUF[1..6] & 0x7F
    xl = m.newlabel('sxl'); a.deflabel(xl)
    a.movb_ld(1, 0); a.extu_b(0, 0); a.xor_rr(0, 3); a.add_imm(1, 1); a.dt(4); a.bf_lbl(xl)
    a.movb_ld(1, 4); a.extu_b(4, 4); a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.cmpeq(4, 0); m.bf_far(e_bad)
    m.imm32(LED_MASK0, 1); a.movb_ld(1, 0); m.imm32(LED_PLAY_ON, 1); a.movb_ld(1, 2); a.and_rr(2, 0); a.extu_b(0, 0)
    a.tst_rr(0, 0); m.bf_far(e_play)                                                      # PLAY LED on
    m.imm32(SQ_STATE, 1); a.movl_ld(1, 0); a.mov_imm(1, 2); a.cmpeq(2, 0); m.bt_far(e_play)
    a.mov_imm(2, 2); a.cmpeq(2, 0); m.bt_far(e_play)                                     # OS: playing / recording
    m.pool_jump()
    rxb(3, 11); rxb(4, 8); rxb(5, 9); rxb(6, 12)
    num_ok(8); num_ok(12)
    m.pool_jump()
    find(8); a.mov_rm_rn(0, 13)                                                           # r13 = block of a, r1 = used?
    a.mov_imm(OP_NEW, 0); a.cmpeq(0, 11); m.bt_far(s_new)
    a.mov_imm(OP_DEL, 0); a.cmpeq(0, 11); m.bt_far(s_del)
    a.mov_imm(OP_COPY, 0); a.cmpeq(0, 11); m.bt_far(s_cpy)
    a.mov_imm(OP_COPY_OVER, 0); a.cmpeq(0, 11); m.bt_far(s_cpy)
    a.bra_lbl(e_bad); a.nop()
    m.pool_jump()

    # ---- NEW a: must be unused; room for a user-default block (same test as the OS, so its "memory full" popup
    #      never shows); the user-default image must carry its size word (else the arena chain would break) ----
    a.deflabel(s_new)
    a.tst_rr(1, 1); m.bf_far(e_used)
    m.imm32(SQ_TEMPLATE, 1); a.movl_ld(1, 0); m.imm32(SQ_NEWSIZE, 1); a.cmpeq(1, 0); m.bf_far(e_bad)
    m.imm32(SQ_BASE, 4); os_call(OS_SQ_FREE); m.imm32(SQ_NEWSIZE, 1); a.cmphi(1, 0); m.bf_far(e_full)   # free > 0x1C20
    a.add_imm(-4, 15); m.imm32(SQ_BASE, 4); a.mov_rm_rn(8, 5); a.mov_rm_rn(15, 6); os_call(OS_SQ_NEW); a.add_imm(4, 15)
    a.mov_imm(ST_OK, 14); a.tst_rr(0, 0); m.bt_far(sel_); a.mov_imm(ST_FULL, 14)
    a.movl_pool(sel_, 2); a.jmp(2); a.nop()
    m.pool_jump()

    # ---- DELETE a: must be used; hidden 100 + 101 first, like the MPC's DO IT ----
    a.deflabel(s_del)
    a.tst_rr(1, 1); m.bt_far(e_empty)
    delete(100); delete(101); m.imm32(SQ_BASE, 4); a.mov_rm_rn(8, 5); os_call(OS_SQ_DEL)
    a.mov_imm(ST_OK, 14); a.movl_pool(sel_, 2); a.jmp(2); a.nop()
    m.pool_jump()

    # ---- COPY a -> b: a used, b != a, b unused unless op 0x12; room for a's block (the OS's own test) ----
    a.deflabel(s_cpy)
    a.tst_rr(1, 1); m.bt_far(e_empty)
    num_ok(9); a.cmpeq(8, 9); m.bt_far(e_bad)
    a.movl_ld(13, 13)                                                                     # r13 = size of a's block
    find(9); ok_t = m.newlabel('sokt'); a.tst_rr(1, 1); a.bt_lbl(ok_t)
    a.mov_imm(OP_COPY_OVER, 0); a.cmpeq(0, 11); m.bf_far(e_used)
    a.deflabel(ok_t)
    m.imm32(SQ_BASE, 4); os_call(OS_SQ_FREE); a.cmphs(0, 13); m.bt_far(e_full)          # size >= free: full
    m.pool_jump()
    delete(100); delete(101)
    m.imm32(SQ_BASE, 4); a.mov_rm_rn(8, 5); a.mov_rm_rn(9, 6); os_call(OS_SQ_COPY)
    a.mov_imm(ST_OK, 14); nf = m.newlabel('snf'); a.tst_rr(0, 0); a.bt_lbl(nf); a.mov_imm(ST_FULL, 14); a.deflabel(nf)
    m.pool_jump()

    # ---- after every change (also a failed copy: 100/101 may be gone): select sel again + redraw the page ----
    a.deflabel(sel_)
    m.imm32(SQ_BASE, 4); a.mov_rm_rn(12, 5); os_call(OS_SQ_SELECT)
    os_call(OS_GUI); a.mov_rm_rn(0, 4); a.mov_imm(1, 5); os_call(OS_REDRAW)
    a.movl_pool(rep_, 2); a.jmp(2); a.nop()
    m.pool_jump()

    for lbl, st_ in ((e_bad, ST_BAD), (e_play, ST_PLAY), (e_used, ST_USED), (e_empty, ST_EMPTY), (e_full, ST_FULL)):
        a.deflabel(lbl); a.mov_imm(st_, 14); a.movl_pool(rep_, 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(rep_)
    a.movb_st(14, 10); a.add_imm(1, 10)
    m.imm32(SQ_CURNUM, 1); a.movw_ld(1, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

# v15 (duncehat, 2026-12-19) TRACKS: mute / solo with the OS's own setters (they also keep the sequence's mute / solo
#   counters at seq +0x1F / +0x1E right, which a plain POKE of track +0x29 never did), the MPC's solo switch, and a page
#   redraw (the same call the TRACK MUTE page makes after a pad: the screen shows the change at once, on every page).
#   Firmware RE: trackmute-findings-2026-12-17 (solo part 2026-12-19). Allowed while playing / recording (the TRACK
#   MUTE page itself does this while playing). Only the CURRENT sequence; fixed OS addresses only.
#     22 TRACK_OP F0 7D 22 id op track val chk F7    op 1 MUTE track val, 2 SOLO track val (track 1..48, val 0/1),
#                                                   3 SOLO_SWITCH val (track 0): u16 0x881D3B78 = val, the flag the
#                                                   OS sets while TRACK MUTE is open in SOLO mode (then only solo
#                                                   tracks play, mutes are ignored), 4 REDRAW (track 0, val 0).
#   reply F0 7D 23 id status bits switch chk F7: status 0 ok, 3 bad request, 7 no current sequence (unused);
#   bits = the track's +0x29 >> 6 (1 = soloed, 2 = muted; 0 for op 3/4), switch = the solo flag afterwards.
TRACK_OP, TRK_LEN = 0x22, 7                                        # RXN = 7D 22 id op track val chk
TOP_MUTE, TOP_SOLO, TOP_SWITCH, TOP_REDRAW = 1, 2, 3, 4
OS_TR_MUTE, OS_TR_SOLO, SOLO_SWITCH = 0x884BC05E, 0x884BC0BA, 0x881D3B78
REC_FLAGS = 0xFD0 + 0x29                                           # track t's flags = seq + 0xFD0 + 48*t + 0x29

def trk_subs(m):
    """v15: ms_trk = TRACK_OP (continues ms_cmd's dispatcher: r10 = reply, after F0 7D 23 id). OS calls keep r8-r14:
    r8 = track, r9 = val, r11 = op, r13 = current sequence, r14 = status. Ends at ms_chk."""
    a = m.a
    e_bad, e_empty, rdw, rep_, done = [m.newlabel(x) for x in ('tbad', 'temp', 'trdw', 'trep', 'tdone')]
    t_sw, t_set = m.newlabel('tsw'), m.newlabel('tset')
    def os_call(addr): m.imm32(addr, 2); a.jsr(2); a.nop()
    def rxb(off, rd): m.imm32(RXBUF + off, 1); a.movb_ld(1, rd); a.extu_b(rd, rd)

    a.deflabel('ms_trk')
    ld(m, RXN, 0); a.mov_imm(TRK_LEN, 1); a.cmpeq(1, 0); m.bf_far(e_bad)
    m.imm32(RXBUF + 1, 1); a.mov_imm(0, 3); a.mov_imm(TRK_LEN - 2, 4)                 # chk = XOR RXBUF[1..5] & 0x7F
    xl = m.newlabel('txl'); a.deflabel(xl)
    a.movb_ld(1, 0); a.extu_b(0, 0); a.xor_rr(0, 3); a.add_imm(1, 1); a.dt(4); a.bf_lbl(xl)
    a.movb_ld(1, 4); a.extu_b(4, 4); a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.cmpeq(4, 0); m.bf_far(e_bad)
    rxb(3, 11); rxb(4, 8); rxb(5, 9)
    a.mov_imm(1, 0); a.cmphi(0, 9); m.bt_far(e_bad)                                       # val 0 / 1
    m.imm32(CURSEQ, 1); a.movl_ld(1, 13)
    m.imm32(SQ_DUMMY, 2); a.cmpeq(2, 13); m.bt_far(e_empty)                              # "(unused)": never write it
    m.pool_jump()
    a.mov_imm(TOP_MUTE, 0); a.cmpeq(0, 11); m.bt_far(t_set)
    a.mov_imm(TOP_SOLO, 0); a.cmpeq(0, 11); m.bt_far(t_set)
    a.tst_rr(8, 8); m.bf_far(e_bad)                                                       # op 3 / 4: track 0
    a.mov_imm(TOP_SWITCH, 0); a.cmpeq(0, 11); m.bt_far(t_sw)
    a.mov_imm(TOP_REDRAW, 0); a.cmpeq(0, 11); m.bf_far(e_bad)
    a.tst_rr(9, 9); m.bf_far(e_bad)
    a.movl_pool(rdw, 2); a.jmp(2); a.nop()
    m.pool_jump()

    a.deflabel(t_sw)
    m.imm32(SOLO_SWITCH, 1); a.movw_st(9, 1)
    a.movl_pool(rdw, 2); a.jmp(2); a.nop()
    m.pool_jump()

    a.deflabel(t_set)                                                                     # 1 <= track <= 48
    a.mov_imm(1, 0); a.cmphs(0, 8); m.bf_far(e_bad); a.mov_imm(48, 0); a.cmphi(0, 8); m.bt_far(e_bad)
    a.mov_rm_rn(13, 4); a.mov_rm_rn(8, 5); a.mov_rm_rn(9, 6)
    nm = m.newlabel('tnm'); a.mov_imm(TOP_SOLO, 0); a.cmpeq(0, 11); a.bt_lbl(nm)
    os_call(OS_TR_MUTE); a.movl_pool(rdw, 2); a.jmp(2); a.nop()
    a.deflabel(nm); os_call(OS_TR_SOLO)
    m.pool_jump()

    a.deflabel(rdw)                                                                       # redraw the current page
    os_call(OS_GUI); a.mov_rm_rn(0, 4); a.mov_imm(1, 5); os_call(OS_REDRAW)
    a.mov_imm(ST_OK, 14)
    a.mov_imm(0, 3); a.tst_rr(8, 8); a.bt_lbl(done)                                       # bits (op 1 / 2 only)
    a.mov_rm_rn(8, 1); a.shll2(1); a.shll2(1); a.mov_rm_rn(1, 2); a.add_rr(1, 2); a.add_rr(2, 1)   # r1 = 48 * track
    m.imm32(REC_FLAGS, 2); a.add_rr(2, 1); a.add_rr(13, 1); a.movb_ld(1, 3); a.extu_b(3, 3)
    a.shlr2(3); a.shlr2(3); a.shlr2(3)
    a.deflabel(done)
    a.movl_pool(rep_, 2); a.jmp(2); a.nop()
    m.pool_jump()

    for lbl, st_ in ((e_bad, ST_BAD), (e_empty, ST_EMPTY)):
        a.deflabel(lbl); a.mov_imm(st_, 14); a.mov_imm(0, 3); a.movl_pool(rep_, 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(rep_)                                                                      # status, bits, switch
    a.movb_st(14, 10); a.add_imm(1, 10); a.movb_st(3, 10); a.add_imm(1, 10)
    m.imm32(SOLO_SWITCH, 1); a.movw_ld(1, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

# v20 (duncehat, 2026-12-28) PARAMS: get / set any EFFECT (group 8) or unit (group 1) setting with the OS's own parameter
#   manager 0x884E5CD0, the same call the MPC's pages make when the DATA wheel turns a field. The effect setters store
#   the value AND update the DSP (EQ / comp coefficients, C_FX::Connect* on a type change, set load), which a plain POKE
#   of the effect-set record never does. Firmware RE: claude/fx-findings-2026-12-28.md (ids, offsets, ranges). The OS
#   clamps the value itself; the reply gives the value read back afterwards. Runs from the main loop like the page.
#     26 PARAM_OP F0 7D 26 id op i0 i1 i2 v0 v1 v2 chk F7   op 1 GET, 2 SET (then GET); param = i0 | i1<<7 | i2<<14
#                                                          (group << 16 | id, group 1 or 8, id > 0); value = the same
#                                                          21 bits, two's complement (-60 = 0x1FFFC4)
#   reply F0 7D 27 id status v0 v1 v2 chk F7: status 0 ok, 3 bad request, 10 the OS did not take the id; value as above.
#   NB the OS clamps values, but an FX type out of range becomes OFF (0): the app clamps types itself.
#   After a SET the current page is redrawn (the MPC's LCD shows the new value at once).
PARAM_OP, PRM_LEN = 0x26, 11                                       # RXN = 7D 26 id op i0 i1 i2 v0 v1 v2 chk
POP_GET, POP_SET = 1, 2
OS_PARAM, PM_GET, PM_SET = 0x884E5CD0, 0x10, 0x11                   # msg {u32 cmd, s32 value, u32 0, u32 id}
PRM_GROUPS = (1, 8)
# v22 (duncehat, 2026-12-29) SONG: group 6 of the same manager (setter 0x884F1F88, getter 0x884F2158). The app writes a
#   song record with POKE (0x881D89F8 + song x 0x214) and then SETs id 1 (select song): the OS points at the song again and
#   rebuilds its bar / tick tables (0x884BE724), like the SONG page does. ONLY these ids: 1 song, 3 step, 4 sequence of
#   the step, 7 repeats. 2 (song name) and 5 (sequence name) take a POINTER as value (GET would write text there): never.
#   SET only while stopped (status 5 while playing / recording: the sequencer walks the song record).
PRM_SONG, PRM_SONG_IDS = 6, (1, 3, 4, 7)
ST_NOPRM = 10
PMSG = [pg.alloc_buf(16) + 4 * i for i in range(1)][0]
PMSG = [PMSG + 4 * i for i in range(4)]                            # 16 contiguous bytes (alloc_buf: no per-slot init code)

def prm_subs(m):
    """v20: ms_prm = PARAM_OP (continues ms_cmd's dispatcher: r10 = reply, after F0 7D 27 id). OS calls keep r8-r14:
    r8 = param id, r9 = value, r11 = op, r14 = status. Ends at ms_chk."""
    a = m.a
    e_bad, e_nop, rep_, get_, e_run = [m.newlabel(x) for x in ('pbad', 'pnop', 'prep', 'pget', 'prun')]
    def os_call(addr): m.imm32(addr, 2); a.jsr(2); a.nop()
    def rxb(off, rd): m.imm32(RXBUF + off, 1); a.movb_ld(1, rd); a.extu_b(rd, rd)
    def rx21(off, rd):                                                   # rd = b0 | b1 << 7 | b2 << 14 (r0, r1 used)
        rxb(off, rd); rxb(off + 1, 0); a.shll8(0); a.shlr(0); a.or_rr(0, rd)
        rxb(off + 2, 0); a.shll16(0); a.shlr2(0); a.or_rr(0, rd)
    def msg(cmd, vreg):                                                  # PMSG = {cmd, value, 0, id}; r4 = PMSG
        m.imm32(PMSG[0], 4); a.mov_imm(cmd, 0); a.movl_st(0, 4)
        a.mov_rm_rn(4, 1); a.add_imm(4, 1)
        if vreg is None: a.mov_imm(0, 0); a.movl_st(0, 1)
        else: a.movl_st(vreg, 1)
        a.add_imm(4, 1); a.mov_imm(0, 0); a.movl_st(0, 1); a.add_imm(4, 1); a.movl_st(8, 1)

    a.deflabel('ms_prm')
    ld(m, RXN, 0); a.mov_imm(PRM_LEN, 1); a.cmpeq(1, 0); m.bf_far(e_bad)
    m.imm32(RXBUF + 1, 1); a.mov_imm(0, 3); a.mov_imm(PRM_LEN - 2, 4)                  # chk = XOR RXBUF[1..9] & 0x7F
    xl = m.newlabel('pxl'); a.deflabel(xl)
    a.movb_ld(1, 0); a.extu_b(0, 0); a.xor_rr(0, 3); a.add_imm(1, 1); a.dt(4); a.bf_lbl(xl)
    a.movb_ld(1, 4); a.extu_b(4, 4); a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.cmpeq(4, 0); m.bf_far(e_bad)
    rxb(3, 11); rx21(4, 8); rx21(7, 9)
    for _ in range(11): a.shll(9)                                        # sign-extend the value from bit 20
    for _ in range(11): a.shar(9)
    m.pool_jump()
    a.mov_rm_rn(8, 0); a.extu_w(0, 0); a.tst_rr(0, 0); m.bt_far(e_bad)                  # id 0 = nothing
    a.mov_rm_rn(8, 0); a.shlr16(0)
    ok_g, song_, sidok = m.newlabel('pgok'), m.newlabel('psong'), m.newlabel('psidok')
    a.mov_imm(PRM_GROUPS[0], 1); a.cmpeq(1, 0); m.bt_far(ok_g)
    a.mov_imm(PRM_GROUPS[1], 1); a.cmpeq(1, 0); m.bt_far(ok_g)
    a.mov_imm(PRM_SONG, 1); a.cmpeq(1, 0); m.bf_far(e_bad)
    m.pool_jump()
    a.mov_rm_rn(8, 0); a.extu_w(0, 0)                                    # v22: SONG, only the ids without pointers
    for i_ in PRM_SONG_IDS: a.mov_imm(i_, 1); a.cmpeq(1, 0); a.bt_lbl(sidok)
    a.movl_pool(e_bad, 2); a.jmp(2); a.nop()
    a.deflabel(sidok)
    a.mov_imm(POP_SET, 0); a.cmpeq(0, 11); a.bf_lbl(song_)               # reading is fine while playing
    m.imm32(SQ_STATE, 1); a.movl_ld(1, 0)
    a.mov_imm(1, 1); a.cmpeq(1, 0); m.bt_far(e_run)
    a.mov_imm(2, 1); a.cmpeq(1, 0); m.bt_far(e_run)
    a.deflabel(song_)
    m.pool_jump()
    a.deflabel(ok_g)
    m.pool_jump()
    a.mov_imm(POP_GET, 0); a.cmpeq(0, 11); m.bt_far(get_)
    a.mov_imm(POP_SET, 0); a.cmpeq(0, 11); m.bf_far(e_bad)
    msg(PM_SET, 9); os_call(OS_PARAM); a.tst_rr(0, 0); m.bt_far(e_nop)
    os_call(OS_GUI); a.mov_rm_rn(0, 4); a.mov_imm(1, 5); os_call(OS_REDRAW)               # the MPC's page shows it
    m.pool_jump()
    a.deflabel(get_)
    msg(PM_GET, None); os_call(OS_PARAM); a.tst_rr(0, 0); m.bt_far(e_nop)
    m.imm32(PMSG[1], 1); a.movl_ld(1, 9); a.mov_imm(ST_OK, 14)
    a.movl_pool(rep_, 2); a.jmp(2); a.nop()
    m.pool_jump()
    for lbl, st_ in ((e_bad, ST_BAD), (e_nop, ST_NOPRM), (e_run, ST_PLAY)):
        a.deflabel(lbl); a.mov_imm(st_, 14); a.mov_imm(0, 9); a.movl_pool(rep_, 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(rep_)                                                                      # status, value in 3 x 7 bits
    a.movb_st(14, 10); a.add_imm(1, 10)
    a.mov_rm_rn(9, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.mov_rm_rn(9, 0); a.shlr2(0); a.shlr2(0); a.shlr2(0); a.shlr(0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.mov_rm_rn(9, 0); a.shlr8(0); a.shlr2(0); a.shlr2(0); a.shlr2(0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

# v16 (duncehat, 2026-12-23) USB: switch the LOAD page's USB mode on / off from the app, WITHOUT pulling the cable.
#   Firmware RE (claude/usb-findings-2026-12-23.md): the MPC500 has no separate USB page. USB is function 3 of the
#   LOAD page's Type field (byte 0x881C3F5C: 0 Load, 1 Save, 2 Delete, 3 USB, 4 Format). Its "changed" handler
#   0x884D3E6E does everything: -> 3 = USB enter 0x884D39FA (card to USB 0x884A5DB8, USB start 0x884F2B58,
#   0x881C3F58 = 1); away from 3 = USB leave 0x884D3A1C (0x881C3F58 = 0, USB stop 0x884F2B94 = soft disconnect,
#   card remount 0x884A5DC0) + file list again. The stock OS only gets there after a cable pull, because the page
#   handler 0x884D4074 swallows keys and the wheel while the USB cable bit (0xA4000241 bit 3) is set. We set the byte
#   and call the same handler, exactly like the OS does on page enter. Only on the LOAD page; fixed OS calls only.
#   SAFETY: the app must have ejected the drive in Windows BEFORE it sends EXIT (the card goes back to the MPC).
#     24 USB_OP F0 7D 24 id op chk F7    op 1 ENTER (Type -> USB), 2 EXIT (Type -> Load), 3 STATUS (changes nothing)
#   reply F0 7D 25 id status flags mode chk F7: status 0 ok, 3 bad request, 8 MPC not on the LOAD page, 9 already
#   in (ENTER) / not in (EXIT) USB mode; flags bit 0 = USB on (0x881C3F58), bit 1 = cable bit, bit 2 = LOAD page
#   open; mode = 0x881C3F5C afterwards.
USB_OP, USB_LEN = 0x24, 5                                          # RXN = 7D 24 id op chk
UOP_ENTER, UOP_EXIT, UOP_STATUS = 1, 2, 3
ST_PAGE, ST_STATE = 8, 9
LS_HANDLER, LS_MODE, LS_USBON, LS_WASUSB = 0x884D4074, 0x881C3F5C, 0x881C3F58, 0x881C40D4
LS_FIELD, LS_MODE_USB = 0x884D3E6E, 3                              # Type field "changed" handler
USB_REG1 = 0xA4000241                                              # bit 3 = cable (what the OS tests at 0x884F2BBE)
# v17 (2026-12-23 HW): the stock USB stop / start never touch the u16 USB control register 0xA4000234; only power-on
#   writes 1 there (0x884A4BD4). So after our EXIT the PC never mounted the card again (2nd ENTER: MPC "Connected",
#   no drive) until the cable was replugged. JJOS (jv316 0x884A71E8 / 0x884A717E) writes 2 before its stop and 1 before
#   its start: we do the same around the OS's own enter / leave. 1 = USB function on, 2 = off (power-on init
#   0x884F2ABA also clears bit 1 and sets bit 0).
USB_CTRL, USB_CTRL_ON, USB_CTRL_OFF = 0xA4000234, 1, 2
PAGE_HANDLER_OFF = 0x30                                            # page object +0x30 = its event handler
# v21 (duncehat, 2026-12-28) DO IT on the MPC itself ends USB mode, cable in (Rufus: "so I don't have to yank the cable").
#   The LOAD page throws every key away while the cable bit is set (0x884D40D6), so the page never sees it. But the key
#   still goes through the OS's button object first (12 LEVELS -> 0x884E8552): with DO IT on (INPUT_OBJ+0x9C) the press
#   passes the debounce 0x884E869A, which writes the time to INPUT_OBJ+0xB0. That stamp is our signal: no OS code or
#   page pointer is changed. ms_ukey, every fire:
#     not LOAD page / USB off / Type != USB  -> forget everything
#     DO IT off (OS cleared it) or not armed -> ENABLE_DOIT (12 LEVELS blinks = "press me"), remember the stamp
#     stamp changed                          -> press seen: remember the frame
#     press seen, >= UK_DELAY frames ago AND the OS event queue empty -> leave USB exactly like USB_OP EXIT
#   Why wait for the empty queue: the DO IT event the press posted is still in the queue for a moment. After our exit
#   (Type = Load, soft disconnect) keys are no longer thrown away, and a late DO IT on Load would LOAD the selected file
#   (0x884D3A48: mode 0 Load / 1 Save / 2 Delete / 4 Format; mode 3 USB = nothing). With the queue empty it is gone.
#   Same as pulling the cable: eject the drive in Windows first (or at least wait until a copy has finished).
#   USB_OP STATUS flags bit 3 = DO IT armed.
UK_ARM, UK_TS, UK_T0, UK_N = pg.alloc_slot(), pg.alloc_slot(), pg.alloc_slot(), pg.alloc_slot()
# v21b (HW 2026-12-28, Rufus: after the DO IT exit it "doesn't want to reconnect"): our exits leave USB_CTRL at 2 (off,
#   so the PC sees the unplug), and the OS's own USB start (Type -> USB with the wheel) never writes 1 again: the MPC
#   says Connected, the PC sees nothing (the v17 problem). UK_OFF = 1 after any write of 2 by us; ms_ukey writes 1 as soon
#   as it sees USB mode on while UK_OFF is set. USB_OP ENTER writes 1 itself and clears it.
UK_OFF = pg.alloc_slot()
IN_DOIT, IN_STAMP = 0x88483FDC + 0x9C, 0x88483FDC + 0xB0         # INPUT_OBJ: DO IT on, last accepted press (ticks)
OS_ENABLE_DOIT = 0x884E7372                                        # (r4 = INPUT_OBJ, r5 = 1): sets +0x9C, blinks LED 10
UK_DELAY = 4410                                                    # audio frames = 100 ms after the press

def usb_subs(m):
    """v16: ms_usb = USB_OP (continues ms_cmd's dispatcher: r10 = reply, after F0 7D 25 id). OS calls keep r8-r14:
    r11 = op, r12 = LOAD page open (0/1), r13 = new mode, r14 = status. Ends at ms_chk."""
    a = m.a
    e_bad, e_page, e_state, chg, rep_ = [m.newlabel(x) for x in ('ubad', 'upag', 'usta', 'uchg', 'urep')]
    u_ent, u_ext = m.newlabel('uent'), m.newlabel('uext')
    def os_call(addr): m.imm32(addr, 2); a.jsr(2); a.nop()
    def rxb(off, rd): m.imm32(RXBUF + off, 1); a.movb_ld(1, rd); a.extu_b(rd, rd)

    a.deflabel('ms_usb')
    ld(m, RXN, 0); a.mov_imm(USB_LEN, 1); a.cmpeq(1, 0); m.bf_far(e_bad)
    m.imm32(RXBUF + 1, 1); a.mov_imm(0, 3); a.mov_imm(USB_LEN - 2, 4)                 # chk = XOR RXBUF[1..3] & 0x7F
    xl = m.newlabel('uxl'); a.deflabel(xl)
    a.movb_ld(1, 0); a.extu_b(0, 0); a.xor_rr(0, 3); a.add_imm(1, 1); a.dt(4); a.bf_lbl(xl)
    a.movb_ld(1, 4); a.extu_b(4, 4); a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.cmpeq(4, 0); m.bf_far(e_bad)
    rxb(3, 11)
    a.mov_imm(0, 12); np_ = m.newlabel('unp')                                             # r12 = LOAD page open?
    m.imm32(EVQ + 0x68, 1); a.movl_ld(1, 0); a.tst_rr(0, 0); a.bt_lbl(np_)
    a.movl_ld_disp(0, PAGE_HANDLER_OFF, 0); m.imm32(LS_HANDLER, 1); a.cmpeq(1, 0); a.movt(12)
    a.deflabel(np_)
    m.pool_jump()
    a.mov_imm(ST_OK, 14)
    a.mov_imm(UOP_STATUS, 0); a.cmpeq(0, 11); m.bt_far(rep_)
    a.mov_imm(UOP_ENTER, 0); a.cmpeq(0, 11); m.bt_far(u_ent)
    a.mov_imm(UOP_EXIT, 0); a.cmpeq(0, 11); m.bt_far(u_ext)
    a.bra_lbl(e_bad); a.nop()
    m.pool_jump()

    a.deflabel(u_ent)                                                                     # not in USB mode yet
    a.tst_rr(12, 12); m.bt_far(e_page)
    m.imm32(LS_MODE, 1); a.movb_ld(1, 0); a.extu_b(0, 0);
    a.mov_imm(LS_MODE_USB, 2); a.cmpeq(2, 0); m.bt_far(e_state)
    m.imm32(LS_USBON, 1); a.movl_ld(1, 0); a.tst_rr(0, 0); m.bf_far(e_state)
    a.mov_imm(LS_MODE_USB, 13); a.movl_pool(chg, 2); a.jmp(2); a.nop()
    m.pool_jump()

    a.deflabel(u_ext)                                                                     # in USB mode
    a.tst_rr(12, 12); m.bt_far(e_page)
    m.imm32(LS_MODE, 1); a.movb_ld(1, 0); a.extu_b(0, 0); a.mov_imm(LS_MODE_USB, 2); a.cmpeq(2, 0); m.bf_far(e_state)
    a.mov_imm(0, 13); a.movl_pool(chg, 2); a.jmp(2); a.nop()
    m.pool_jump()

    # ---- change the Type field like the OS: byte first, then its handler with {u16 18, u16 0, u32 mode}, r4 = 0
    #      (the call the page itself makes on page enter, 0x884D4344), then draw the page ----
    a.deflabel(chg)
    on_ = m.newlabel('uon'); m.imm32(USB_CTRL, 1)                                       # v17: like JJOS
    a.mov_imm(USB_CTRL_ON, 0); a.mov_imm(LS_MODE_USB, 2); a.cmpeq(2, 13); a.bt_lbl(on_)
    a.mov_imm(USB_CTRL_OFF, 0)
    a.deflabel(on_); a.movw_st(0, 1)
    a.shlr(0); st(m, 0, UK_OFF)                                                       # v21b: 2 -> 1, 1 -> 0
    m.imm32(LS_MODE, 1); a.movb_st(13, 1)
    a.add_imm(-8, 15)
    a.mov_imm(18, 0); a.movw_st(0, 15); a.mov_rm_rn(15, 1); a.add_imm(2, 1); a.mov_imm(0, 0); a.movw_st(0, 1)
    a.movl_st_disp(13, 4, 15)
    a.mov_imm(0, 4); a.mov_rm_rn(15, 5); os_call(LS_FIELD)
    a.add_imm(8, 15)
    os_call(OS_GUI); a.mov_rm_rn(0, 4); a.mov_imm(1, 5); os_call(OS_REDRAW)
    a.mov_imm(ST_OK, 14); a.movl_pool(rep_, 2); a.jmp(2); a.nop()
    m.pool_jump()

    for lbl, st_ in ((e_bad, ST_BAD), (e_page, ST_PAGE), (e_state, ST_STATE)):
        a.deflabel(lbl); a.mov_imm(st_, 14); a.movl_pool(rep_, 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(rep_)                                                                      # status, flags, mode
    a.movb_st(14, 10); a.add_imm(1, 10)
    m.imm32(LS_USBON, 1); a.movl_ld(1, 3); a.tst_rr(3, 3); a.movt(3); a.mov_imm(1, 0); a.xor_rr(0, 3)   # bit 0
    m.imm32(USB_REG1, 1); a.movb_ld(1, 0); a.and_imm(8); a.shlr2(0); a.or_rr(0, 3)                    # bit 1
    a.mov_rm_rn(12, 0); a.shll2(0); a.or_rr(0, 3)                                                       # bit 2
    ld(m, UK_ARM, 0); a.shll2(0); a.shll(0); a.or_rr(0, 3)                                              # bit 3 (v21)
    a.movb_st(3, 10); a.add_imm(1, 10)
    m.imm32(LS_MODE, 1); a.movb_ld(1, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

def ukey_subs(m):
    """v21: ms_ukey = the MPC's own DO IT ends USB mode (see the v21 block above). Subroutine, uses r0-r7 only."""
    a = m.a
    off, done, wait, seen, arm = [m.newlabel(x) for x in ('ukoff', 'ukdn', 'ukwt', 'uksn', 'ukarm')]
    def os_call(addr): m.imm32(addr, 2); a.jsr(2); a.nop()
    a.deflabel('ms_ukey'); a.stsl_pr()
    m.imm32(EVQ + 0x68, 1); a.movl_ld(1, 0); a.tst_rr(0, 0); m.bt_far(off)              # LOAD page open?
    a.movl_ld_disp(0, PAGE_HANDLER_OFF, 0); m.imm32(LS_HANDLER, 1); a.cmpeq(1, 0); m.bf_far(off)
    m.imm32(LS_USBON, 1); a.movl_ld(1, 0); a.tst_rr(0, 0); m.bt_far(off)                 # USB on, Type = USB
    m.imm32(LS_MODE, 1); a.movb_ld(1, 0); a.extu_b(0, 0); a.mov_imm(LS_MODE_USB, 2); a.cmpeq(2, 0); m.bf_far(off)
    nof = m.newlabel('uknof'); ld(m, UK_OFF, 0); a.tst_rr(0, 0); a.bt_lbl(nof)          # v21b: USB on by the OS itself
    m.imm32(USB_CTRL, 1); a.mov_imm(USB_CTRL_ON, 0); a.movw_st(0, 1); sti(m, 0, UK_OFF)  #   after our off: on again
    a.deflabel(nof)
    m.pool_jump()
    ld(m, UK_T0, 3); a.tst_rr(3, 3); m.bf_far(wait)                                     # a press is waiting
    ld(m, UK_ARM, 0); a.tst_rr(0, 0); m.bt_far(arm)
    ld(m, UK_TS, 4); m.imm32(IN_STAMP, 2); a.movl_ld(2, 0); a.cmpeq(4, 0); m.bf_far(seen)
    m.imm32(IN_DOIT, 2); a.movl_ld(2, 0); a.tst_rr(0, 0); m.bf_far(done)                 # still armed: nothing to do
    m.pool_jump()
    a.deflabel(arm)                                                                       # DO IT on, stamp remembered
    m.imm32(0x88483FDC, 4); a.mov_imm(1, 5); os_call(OS_ENABLE_DOIT)
    m.imm32(IN_STAMP, 2); a.movl_ld(2, 0); st(m, 0, UK_TS); sti(m, 1, UK_ARM)
    a.movl_pool(done, 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(seen)                                                                      # pressed: wait, then leave
    m.imm32(FRAMES, 1); a.movl_ld(1, 0); a.mov_imm(1, 1); a.or_rr(1, 0); st(m, 0, UK_T0)  # (| 1: never 0)
    a.movl_pool(done, 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(wait)                                                                      # r3 = frame of the press
    m.imm32(FRAMES, 1); a.movl_ld(1, 0); a.sub(3, 0); m.imm32(UK_DELAY, 1); a.cmphs(1, 0); m.bf_far(done)
    m.imm32(EVQ, 1); a.movl_ld_disp(1, 4, 0); a.movl_ld_disp(1, 8, 2); a.cmpeq(0, 2); m.bf_far(done)   # queue empty?
    sti(m, 0, UK_T0); sti(m, 0, UK_ARM); ld(m, UK_N, 0); a.add_imm(1, 0); st(m, 0, UK_N)
    m.imm32(USB_CTRL, 1); a.mov_imm(USB_CTRL_OFF, 0); a.movw_st(0, 1); sti(m, 1, UK_OFF)  # v17: off before the stop
    m.imm32(LS_MODE, 1); a.mov_imm(0, 0); a.movb_st(0, 1)                                 # Type = Load
    a.add_imm(-8, 15)
    a.mov_imm(18, 0); a.movw_st(0, 15); a.mov_rm_rn(15, 1); a.add_imm(2, 1); a.mov_imm(0, 0); a.movw_st(0, 1)
    a.mov_imm(0, 0); a.movl_st_disp(0, 4, 15)
    a.mov_imm(0, 4); a.mov_rm_rn(15, 5); os_call(LS_FIELD)                                # USB leave, remount, file list
    a.add_imm(8, 15)
    os_call(OS_GUI); a.mov_rm_rn(0, 4); a.mov_imm(1, 5); os_call(OS_REDRAW)
    a.movl_pool(done, 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(off); sti(m, 0, UK_ARM); sti(m, 0, UK_T0)
    a.deflabel(done); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()

# v18 (duncehat, 2026-12-23) FAST READS. The app's loads were limited by PEEK's nibble format: 32 data bytes = 70 B on
#   the wire (46 %). Two new commands; nothing else changes (PEEK 12 stays for old apps and tools):
#     28 PEEK7 F0 7D 28 id addr5x7 n chk F7  (n 1..63)  -> F0 7D 29 id n <packed7 of n bytes> chk F7
#        n = 63: 79 B on the wire (80 % data). packed7 as the views: groups of 7 bytes, 1 byte with the high bits
#        (bit j = byte j) + the 7 low 7-bit parts. Refused (length, chk, n 0 or > 63): F0 7D 29 id 7F chk F7.
#     2A HASH  F0 7D 2A id addr5x7 len2x7 chk F7      -> F0 7D 2B id st h5x7 chk F7
#        h = FNV-1a over the u32 words (as mov.l reads them, little endian): h = 0x811C9DC5; h = (h ^ w) * 0x01000193.
#        st 0 ok (h), 3 bad request (length, chk, len 0 / > 4096 / not a multiple of 4, addr not 4-aligned, range
#        not inside 0x88000000..0x8FFFFFFF = SDRAM; h = 0). 4096 B = 1024 words, ~6200 instructions in one fire (the
#        PADS view already does ~16,500). Interrupts are never blocked. The app hashes a sequence it has cached and
#        only reads it again when the hash differs.
#   chk (both ways) = XOR of the bytes after F0 7D up to the chk, & 0x7F (as USB_OP).
PEEK7, PK7_LEN, PK7_MAX, PK7_BAD = 0x28, 10, 63, 0x7F           # RXN = 7D 28 id a0..a4 n chk
HASH, HASH_LEN, HASH_MAX = 0x2A, 11, 4096                         # RXN = 7D 2A id a0..a4 l0 l1 chk
FNV_SEED, FNV_PRIME = 0x811C9DC5, 0x01000193
# v19 (duncehat, 2026-12-23) SEQ_DUMP: PEEK7 still sends 16 bytes per note, but from one note to the next most of them
#   stay the same (type 0x90, the zero bytes, often track / length / the high tick bytes). So: per event a u16 mask
#   (bit j = byte j differs from the event before) + only those bytes; ~6-7 bytes per note instead of 16.
#     2C SEQ_DUMP F0 7D 2C id addr5x7 count2x7 flags chk F7      -> F0 7D 2D id st n <packed7 of the stream> chk F7
#        addr = first event (x4), count = events at most (1..16383), flags bit 0 = FIRST: the event before counts as
#        16 zero bytes (start of the event list), else it is the 16 bytes at addr - 16 (straight from memory: the MPC
#        keeps no state between requests, so two requests can be in flight). The MPC puts in as many whole events as
#        fit in DUMP_RAW stream bytes (n of them, in order; the app asks again for the rest).
#        stream per event: mask lo, mask hi, then byte j for every set bit j (j = 0..15).
#        st 0 ok, 3 bad request (length, chk, count 0, addr not x4, range not inside SDRAM): n = 0, no stream.
#   Cost: ~260 instructions per event, at most 31 events (~8000) in one fire. Interrupts never blocked.
SEQ_DUMP, DUMP_LEN, DUMP_RAW, DUMP_FIRST = 0x2C, 12, 62, 1        # RXN = 7D 2C id a0..a4 c0 c1 flags chk
ZERO16 = pg.alloc_buf(16)                                         # "the event before the first one" (zeroed)
RAW = pg.alloc_buf(64)                                            # the stream before packed7

def dump_ref(mem, addr, count, first, raw_max=DUMP_RAW):
    """Python reference of SEQ_DUMP (mem(a, n) -> bytes): -> (n events, stream bytes)."""
    prev = bytes(16) if first else mem(addr - 16, 16)
    out = bytearray(); n = 0
    for i in range(count):
        cur = mem(addr + 16 * i, 16)
        diff = [j for j in range(16) if cur[j] != prev[j]]
        if len(out) + 2 + len(diff) > raw_max: break
        mask = sum(1 << j for j in diff)
        out += bytes([mask & 0xFF, mask >> 8]) + bytes(cur[j] for j in diff)
        prev = cur; n += 1
    return n, bytes(out)
RAM_TOP5 = 0x11                                                   # addr >> 27 == 0x11: 0x88000000..0x8FFFFFFF

def fast_subs(m):
    """v18: ms_pk7 = PEEK7, ms_hash = HASH. Continue ms_cmd's dispatcher (r10 = reply, after F0 7D cmd+1 id); end at
    ms_chk. No OS calls."""
    a = m.a
    def rx_v(off, nb):                                            # r0 = nb 7-bit bytes at RXBUF+off (LSB first); r1, r2
        a.mov_imm(0, 0)
        for i in reversed(range(nb)):
            a.shll2(0); a.shll2(0); a.shll2(0); a.shll(0); m.imm32(RXBUF + off + i, 1); a.movb_ld(1, 2); a.extu_b(2, 2); a.or_rr(2, 0)
    def rx_chk(n, bad):                                           # RXN == n and chk right, else -> bad. r0-r4
        ld(m, RXN, 0); a.mov_imm(n, 1); a.cmpeq(1, 0); m.bf_far(bad)
        m.imm32(RXBUF + 1, 1); a.mov_imm(0, 3); a.mov_imm(n - 2, 4)
        xl = m.newlabel('fxl'); a.deflabel(xl)
        a.movb_ld(1, 0); a.extu_b(0, 0); a.xor_rr(0, 3); a.add_imm(1, 1); a.dt(4); a.bf_lbl(xl)
        a.movb_ld(1, 4); a.extu_b(4, 4); a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.cmpeq(4, 0); m.bf_far(bad)
    def top5(r):                                                  # r0 = r >> 27
        a.mov_rm_rn(r, 0); a.shlr16(0); a.shlr8(0); a.shlr2(0); a.shlr(0)
    def pack7():                                                  # r5 bytes at r4 -> packed7 at r10. r0-r3, r12
        kgl = m.newlabel('pgl'); kge = m.newlabel('pge'); a.deflabel(kgl); a.tst_rr(5, 5); a.bt_lbl(kge)
        a.mov_rm_rn(10, 12); a.add_imm(1, 10); a.mov_imm(0, 3); a.mov_imm(1, 1); a.mov_imm(7, 2)   # r12 = high-bit byte, r1 = bit
        kbl = m.newlabel('pbl'); kbe = m.newlabel('pbe'); a.deflabel(kbl)
        a.movb_ld(4, 0); a.add_imm(1, 4); a.tst_imm(0x80); khb = m.newlabel('phb'); a.bt_lbl(khb); a.or_rr(1, 3); a.deflabel(khb)
        a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10); a.shll(1)
        a.dt(5); a.bt_lbl(kbe); a.dt(2); a.bf_lbl(kbl)
        a.deflabel(kbe); a.movb_st(3, 12); a.bra_lbl(kgl); a.nop()
        a.deflabel(kge)

    # ---- PEEK7 ----
    kbad = m.newlabel('kbad')
    a.deflabel('ms_pk7')
    rx_chk(PK7_LEN, kbad)
    m.pool_jump()
    rx_v(3, 5); a.mov_rm_rn(0, 4)                                 # r4 = source
    m.imm32(RXBUF + 8, 1); a.movb_ld(1, 5); a.extu_b(5, 5)        # r5 = n
    a.tst_rr(5, 5); m.bt_far(kbad)
    a.mov_imm(PK7_MAX, 0); a.cmphs(5, 0); m.bf_far(kbad)          # T = 63 >= n
    a.movb_st(5, 10); a.add_imm(1, 10)
    pack7()
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(kbad); a.mov_imm(PK7_BAD, 0); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

    # ---- HASH ----
    hbad = m.newlabel('hbad'); hrep = m.newlabel('hrep')
    a.deflabel('ms_hash')
    rx_chk(HASH_LEN, hbad)
    m.pool_jump()
    rx_v(3, 5); a.mov_rm_rn(0, 11)                                # r11 = addr
    rx_v(8, 2); a.mov_rm_rn(0, 12)                                # r12 = len
    a.tst_rr(12, 12); m.bt_far(hbad)
    m.imm32(HASH_MAX, 0); a.cmphs(12, 0); m.bf_far(hbad)          # T = 4096 >= len
    a.mov_rm_rn(11, 0); a.or_rr(12, 0); a.tst_imm(3); m.bf_far(hbad)   # addr and len 4-aligned
    top5(11); a.mov_imm(RAM_TOP5, 1); a.cmpeq(1, 0); m.bf_far(hbad)
    a.mov_rm_rn(11, 2); a.add_rr(12, 2); a.add_imm(-1, 2); top5(2); a.mov_imm(RAM_TOP5, 1); a.cmpeq(1, 0); m.bf_far(hbad)
    m.pool_jump()
    m.imm32(FNV_SEED, 3); m.imm32(FNV_PRIME, 6); a.shlr2(12)      # r3 = h, r12 = words
    hl = m.newlabel('hl'); a.deflabel(hl)
    a.movl_ld_inc(11, 0); a.xor_rr(0, 3); a.mul_l(6, 3); a.sts_macl(3); a.dt(12); a.bf_lbl(hl)
    a.mov_imm(ST_OK, 7); a.bra_lbl(hrep); a.nop()
    a.deflabel(hbad); a.mov_imm(ST_BAD, 7); a.mov_imm(0, 3)
    a.deflabel(hrep); a.movb_st(7, 10); a.add_imm(1, 10)
    for _ in range(5):
        a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10); a.shlr2(3); a.shlr2(3); a.shlr2(3); a.shlr(3)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

    # ---- SEQ_DUMP (v19). r8 / r9 belong to ms_rx (its RX read pointer and the queue's write pointer): saved ----
    dbad = m.newlabel('dbad'); dpop = m.newlabel('dpop')
    a.deflabel('ms_dump')
    a.movl_st_dec(8, 15); a.movl_st_dec(9, 15)
    rx_chk(DUMP_LEN, dbad)
    m.pool_jump()
    rx_v(3, 5); a.mov_rm_rn(0, 11)                                # r11 = first event
    rx_v(8, 2); a.mov_rm_rn(0, 12)                                # r12 = count
    a.tst_rr(12, 12); m.bt_far(dbad)
    a.mov_rm_rn(11, 0); a.tst_imm(3); m.bf_far(dbad)
    m.imm32(ZERO16, 9)                                            # r9 = the event before: 16 zeros (FIRST) ...
    m.imm32(RXBUF + 10, 1); a.movb_ld(1, 0); a.tst_imm(DUMP_FIRST); dfz = m.newlabel('dfz'); a.bf_lbl(dfz)
    a.mov_rm_rn(11, 9); a.add_imm(-16, 9)                         # ... or the 16 bytes before addr (in SDRAM too;
    top5(9); a.mov_imm(RAM_TOP5, 1); a.cmpeq(1, 0); m.bf_far(dbad)   # ZERO16 is our own scratch, uncached 0xA8..)
    a.deflabel(dfz)
    top5(11); a.mov_imm(RAM_TOP5, 1); a.cmpeq(1, 0); m.bf_far(dbad)
    a.mov_rm_rn(12, 2); a.shll2(2); a.shll2(2); a.add_rr(11, 2); a.add_imm(-1, 2)   # last byte asked for
    top5(2); a.mov_imm(RAM_TOP5, 1); a.cmpeq(1, 0); m.bf_far(dbad)
    m.pool_jump()
    m.imm32(RAW, 8); a.mov_imm(DUMP_RAW, 7); a.mov_imm(0, 6)       # r8 = stream out, r7 = room, r6 = n
    dl = m.newlabel('dl'); dend = m.newlabel('dend'); a.deflabel(dl)
    a.tst_rr(12, 12); a.bt_lbl(dend)
    a.mov_rm_rn(11, 1); a.mov_rm_rn(9, 2); a.mov_imm(0, 3); a.mov_imm(1, 4); a.mov_imm(16, 5); a.mov_imm(0, 14)
    dml = m.newlabel('dml'); dms = m.newlabel('dms'); a.deflabel(dml)               # r3 = mask, r14 = bytes that differ
    a.movb_ld(1, 0); a.add_imm(1, 1); a.movb_ld(2, 13); a.add_imm(1, 2); a.cmpeq(0, 13); a.bt_lbl(dms)
    a.or_rr(4, 3); a.add_imm(1, 14)
    a.deflabel(dms); a.shll(4); a.dt(5); a.bf_lbl(dml)
    a.mov_rm_rn(14, 0); a.add_imm(2, 0); a.cmpgt(7, 0); a.bt_lbl(dend)            # doesn't fit any more: done
    a.sub(0, 7)
    a.mov_rm_rn(3, 0); a.movb_st(0, 8); a.add_imm(1, 8); a.shlr8(0); a.movb_st(0, 8); a.add_imm(1, 8)
    a.mov_rm_rn(11, 1); a.mov_imm(1, 4); a.mov_imm(16, 5)
    del_ = m.newlabel('del'); des = m.newlabel('des'); a.deflabel(del_)
    a.tst_rr(4, 3); a.bt_lbl(des); a.movb_ld(1, 0); a.movb_st(0, 8); a.add_imm(1, 8)
    a.deflabel(des); a.add_imm(1, 1); a.shll(4); a.dt(5); a.bf_lbl(del_)
    a.mov_rm_rn(11, 9); a.add_imm(16, 11); a.add_imm(1, 6); a.add_imm(-1, 12)
    a.bra_lbl(dl); a.nop()
    a.deflabel(dend)
    a.mov_imm(ST_OK, 0); a.movb_st(0, 10); a.add_imm(1, 10); a.movb_st(6, 10); a.add_imm(1, 10)
    m.imm32(RAW, 4); a.mov_imm(DUMP_RAW, 5); a.sub(7, 5)
    pack7()
    a.bra_lbl(dpop); a.nop()
    a.deflabel(dbad); a.mov_imm(ST_BAD, 0); a.movb_st(0, 10); a.add_imm(1, 10); a.mov_imm(0, 0); a.movb_st(0, 10); a.add_imm(1, 10)
    a.deflabel(dpop); a.movl_ld_inc(15, 9); a.movl_ld_inc(15, 8)
    a.movl_pool('ms_chk', 2); a.jmp(2); a.nop()
    m.pool_jump()

def fire(m):
    a = m.a
    call(m, 'ms_maint')
    m.imm32(pg.addr['dlabels'][CNTL], 12)
    for ch in "SENT ": a.mov_imm(ord(ch), 0); a.movb_st(0, 12); a.add_imm(1, 12)
    ld(m, SENT, 4); a.mov_imm(5, 13); call(m, 'ms_dec')
    for ch in " SK ": a.mov_imm(ord(ch), 0); a.movb_st(0, 12); a.add_imm(1, 12)
    ld(m, SKIP, 4); a.mov_imm(2, 13); call(m, 'ms_dec')
    a.mov_imm(ord(' '), 0); a.movb_st(0, 12); a.add_imm(1, 12); a.movb_st(0, 12)
    m.imm32(EVQ + 0x70, 1); a.mov_imm(1, 0); a.movl_st(0, 1)
pg.on_fire(fire)

def inactive_and_subs(m):
    """(v8) le subroutine stanno dopo il ramo 'pagina non aperta' del framework: il suo salto corto (bra, 4 KB) non
    deve attraversarle"""
    a = m.a
    call(m, 'ms_maint')
    a.movl_pool('ms_end', 2); a.jmp(2); a.nop()
    m.pool_jump()
    # ---- ms_dec: r4 in decimale, r13 cifre, a r12 (r12 += r13) ----
    a.deflabel('ms_dec'); a.stsl_pr(); a.add_rr(13, 12); a.mov_rm_rn(12, 11)
    dl = m.newlabel('dl'); a.deflabel(dl); a.mov_imm(10, 5); pg._hcall(m, '__udiv'); a.mov_rm_rn(0, 4)
    a.add_imm(-1, 11); a.mov_rm_rn(1, 0); a.add_imm(0x30, 0); a.movb_st(0, 11); a.dt(13); a.bf_lbl(dl)
    a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    # ---- ms_send: r4 = pacchetto, r5 = lunghezza -> pipe USB se viva, altrimenti coda TX dell'OS (MIDI OUT DIN).
    #      r0 = 1 mandato, 0 niente posto (riprovare). r0-r7 ----
    a.deflabel('ms_send'); a.stsl_pr()
    a.movl_st_dec(4, 15); a.movl_st_dec(5, 15)
    a.movl_pool('ms_usbpush', 2); a.jsr(2); a.nop()
    a.movl_ld_inc(15, 5); a.movl_ld_inc(15, 4)
    a.cmppz(0); snx = m.newlabel('snx'); a.bt_lbl(snx)                                    # pipe viva: solo USB
    a.bsr_lbl('ms_dinsend'); a.nop()
    a.deflabel(snx); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    # ---- ms_usbpush: r4 = pacchetto, r5 = lunghezza -> coda TX della pipe. r0 = 1 messo, 0 niente posto, -1 pipe spenta.
    #      r0-r7 ----
    a.deflabel('ms_usbpush'); a.stsl_pr(); upx = m.newlabel('upx'); upn = m.newlabel('upn'); upf = m.newlabel('upf')
    a.movl_pool('ms_upipe', 2); a.jsr(2); a.nop(); a.tst_rr(0, 0); m.bt_far(upn); a.mov_rm_rn(0, 6)
    a.movl_ld_disp(6, U_TXW, 1); a.movl_ld_disp(6, U_TXR, 2); a.sub(1, 2); a.add_imm(-1, 2)
    m.imm32(U_TXSZ - 1, 3); a.and_rr(3, 2); a.cmphs(5, 2); m.bf_far(upf)                  # posto libero >= lunghezza
    a.mov_rm_rn(6, 7); m.imm32(U_TX, 0); a.add_rr(0, 7)
    upl = m.newlabel('upl'); a.deflabel(upl)
    a.movb_ld(4, 0); a.add_imm(1, 4); a.mov_rm_rn(7, 2); a.add_rr(1, 2); a.movb_st(0, 2); a.add_imm(1, 1); a.and_rr(3, 1)
    a.dt(5); a.bf_lbl(upl)
    a.movl_st_disp(1, U_TXW, 6)                                                           # indice per ultimo
    a.bra_lbl(upx); a.mov_imm(1, 0)
    a.deflabel(upf); a.bra_lbl(upx); a.mov_imm(0, 0)
    a.deflabel(upn); a.mov_imm(-1, 0)
    a.deflabel(upx); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    upipe_base(m, 'ms_upipe', need_alive=True)
    # ---- ms_dinsend: r4 = pacchetto, r5 = lunghezza -> coda TX dell'OS. r0 = 1 messo, 0 niente posto / riprovare. r0-r7 ----
    # v12 (duncehat, 2026-12-13) CRACKLE FIX: v11 copied the whole packet with interrupts blocked. On HW a 70-byte packet
    #   (PEEK 32 reply) crackled, <= 56 bytes didn't (tools/burst_probe.py; emulator: longest blocked stretch 575 vs <= 463
    #   instructions). Now: check room (blocked), then copy in pieces of at most DIN_CHUNK bytes, blocked only per piece.
    #   The write pointer moves only at the end, so the TX interrupt never sends half a packet. Each piece first checks
    #   that nobody else (OS MIDI OUT: clock, notes) wrote into the queue meanwhile; if so: give up (r0 = 0, the caller
    #   retries the whole packet later). The bytes we already put after the write pointer are not sent: harmless.
    a.deflabel('ms_dinsend')
    a.movl_st_dec(8, 15)                                                                 # r8 = pezzi (salvato)
    a.stc_sr(7); a.mov_rm_rn(7, 0); a.or_imm(0xF0); a.ldc_sr(0)                          # bloccati: c'e' posto?
    m.imm32(TXWR, 6); a.movl_ld(6, 2); m.imm32(TXRD, 1); a.movl_ld(1, 0); a.sub(2, 0); a.add_imm(-1, 0); a.and_imm(0x7F)
    full = m.newlabel('full'); a.cmpge(5, 0); a.bf_lbl(full)
    a.mov_rm_rn(2, 3); a.ldc_sr(7)                                                       # r3 = scrittura all'inizio
    pc_ = m.newlabel('dpc'); sl = m.newlabel('sl'); sw = m.newlabel('sw'); sn = m.newlabel('sn'); dd = m.newlabel('dd')
    a.deflabel(pc_)                                                                      # un pezzo:
    a.mov_rm_rn(7, 0); a.or_imm(0xF0); a.ldc_sr(0)                                       #   bloccati
    a.movl_ld(6, 0); a.cmpeq(3, 0); a.bf_lbl(full)                                       #   qualcuno ha scritto: rinuncia
    m.imm32(TXQ_END, 1); a.mov_imm(DIN_CHUNK, 8)
    a.deflabel(sl)
    a.movb_ld(4, 0); a.add_imm(1, 4); a.movb_st(0, 2); a.cmpeq(1, 2); a.bf_lbl(sw); m.imm32(TXQ, 2); a.bra_lbl(sn); a.nop()
    a.deflabel(sw); a.add_imm(1, 2); a.deflabel(sn)
    a.dt(5); a.bt_lbl(dd)                                                                #   tutto copiato (ancora bloccati)
    a.dt(8); a.bf_lbl(sl)
    a.ldc_sr(7); a.bra_lbl(pc_); a.nop()                                                 #   fine pezzo: sbloccati, avanti
    a.deflabel(dd); a.movl_st(2, 6); a.ldc_sr(7)                                         # pacchetto intero: si parte
    a.movl_ld_inc(15, 8); a.rts(); a.mov_imm(1, 0)
    a.deflabel(full); a.ldc_sr(7); a.movl_ld_inc(15, 8); a.rts(); a.mov_imm(0, 0)
    m.pool_jump()
    # ---- ms_mbox: r0 = indirizzo della cassetta (loader con firme + 'SCR1'), 0 se non c'e'. r0-r3 ----
    a.deflabel('ms_mbox'); nmb = m.newlabel('nmb')
    m.imm32(MGR, 1); a.movl_ld_disp(1, 4, 2); a.tst_rr(2, 2); a.bt_lbl(nmb)
    a.mov_rm_rn(2, 1); a.add_imm(0x40, 1)                                                # (mov.l @(disp) arriva solo a 60)
    a.movl_ld(1, 0); m.imm32(SCRATCH_MAGIC, 3); a.cmpeq(3, 0); a.bf_lbl(nmb)
    a.movl_ld_disp(1, 4, 0); m.imm32(SIG2, 3); a.cmpeq(3, 0); a.bf_lbl(nmb)
    m.imm32(MBOX_OFF, 0); a.add_rr(2, 0); a.movl_ld(0, 3); m.imm32(MBOX_MAGIC, 2); a.cmpeq(2, 3); a.bf_lbl(nmb)
    a.rts(); a.nop()
    a.deflabel(nmb); a.rts(); a.mov_imm(0, 0)
    m.pool_jump()
    # ---- ms_vbox: r0 = B+VBOX_OFF se c'e' la cassetta delle viste ('O5V1'), altrimenti 0. r0-r3 ----
    a.deflabel('ms_vbox'); nvb = m.newlabel('nvb')
    m.imm32(MGR, 1); a.movl_ld_disp(1, 4, 2); a.tst_rr(2, 2); a.bt_lbl(nvb)
    a.mov_rm_rn(2, 1); a.add_imm(0x40, 1)
    a.movl_ld(1, 0); m.imm32(SCRATCH_MAGIC, 3); a.cmpeq(3, 0); a.bf_lbl(nvb)
    a.movl_ld_disp(1, 4, 0); m.imm32(SIG2, 3); a.cmpeq(3, 0); a.bf_lbl(nvb)
    m.imm32(VBOX_OFF, 0); a.add_rr(2, 0); a.movl_ld(0, 3); m.imm32(VBOX_MAGIC, 2); a.cmpeq(2, 3); a.bf_lbl(nvb)
    a.rts(); a.nop()
    a.deflabel(nvb); a.rts(); a.mov_imm(0, 0)
    m.pool_jump()
    # ---- ms_valive: r4 = casella -> T = viva (battito recente). r0-r2 ----
    a.deflabel('ms_valive'); vdead = m.newlabel('vdead')                                 # (v9) morta: battito 0 o lunghezza assurda
    a.movl_ld_disp(4, V_ALIVE, 0); a.tst_rr(0, 0); a.bt_lbl(vdead)                         # casella mai scritta / RAM sporca
    a.movl_ld_disp(4, V_LEN, 1); m.imm32(V_PAYMAX + 1, 2); a.cmphs(2, 1); a.bt_lbl(vdead)
    m.imm32(FRAMES, 1); a.movl_ld(1, 2); a.sub(0, 2)
    m.imm32(VALIVE, 1); a.cmphs(1, 2); a.rts(); a.movt(0)                                   # T = (adesso - battito) >= VALIVE
    a.deflabel(vdead); a.rts(); a.mov_imm(1, 0)
    # ---- ms_vfind: r0 = prima vista viva da mandare (seq != mandato), 0 = nessuna. Ogni VKEEP rimanda tutto. r0-r7 ----
    a.deflabel('ms_vfind'); a.stsl_pr(); vfx = m.newlabel('vfx')
    a.movl_pool('ms_vbox', 2); a.jsr(2); a.nop(); a.tst_rr(0, 0); m.bt_far(vfx); a.mov_rm_rn(0, 5)
    m.imm32(FRAMES, 1); a.movl_ld(1, 6); ld(m, VREF, 0); a.mov_rm_rn(6, 2); a.sub(0, 2)
    nrf = m.newlabel('nrf'); rfy = m.newlabel('rfy'); a.tst_rr(0, 0); a.bt_lbl(rfy)          # VREF = 0: primo giro
    m.imm32(VKEEP, 1); a.cmphs(1, 2); a.bf_lbl(nrf)
    a.deflabel(rfy)
    m.imm32(VSENT, 1); a.mov_imm(-1, 0); a.mov_imm(VBOX_N, 2)
    rfl = m.newlabel('rfl'); a.deflabel(rfl); a.movl_st(0, 1); a.add_imm(4, 1); a.dt(2); a.bf_lbl(rfl)
    a.mov_rm_rn(6, 0); a.or_imm(1); st(m, 0, VREF)                                        # (mai 0)
    a.deflabel(nrf); a.mov_imm(1, 7)
    vl = m.newlabel('vl'); vn = m.newlabel('vn'); a.deflabel(vl)
    a.mov_rm_rn(7, 4); a.shll8(4); a.shll2(4); a.add_rr(5, 4)                                 # r4 = casella N
    a.movl_pool('ms_valive', 2); a.jsr(2); a.nop(); a.tst_rr(0, 0); a.bf_lbl(vn)
    a.movl_ld_disp(4, V_SEQ, 0); m.imm32(VSENT, 1); a.mov_rm_rn(7, 2); a.shll2(2); a.add_rr(2, 1); a.movl_ld(1, 3)
    a.cmpeq(3, 0); vf = m.newlabel('vf'); a.bf_lbl(vf)
    a.deflabel(vn); a.add_imm(1, 7); a.mov_imm(VBOX_N, 0); a.cmpeq(0, 7); a.bf_lbl(vl)
    a.deflabel(vfx); a.mov_imm(0, 0); a.ldsl_pr(); a.rts(); a.nop()
    a.deflabel(vf); a.mov_rm_rn(7, 0); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    # ---- ms_maint: a ogni fire (pagina aperta o no) ----
    def putc(v): a.mov_imm(v if v < 128 else v - 256, 0); a.movb_st(0, 10); a.add_imm(1, 10)
    def v35(r):                                                  # r -> 5 byte da 7 bit (LSB prima); usa r0, r1
        a.mov_rm_rn(r, 1)
        for _ in range(5):
            a.mov_rm_rn(1, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10); a.shlr2(1); a.shlr2(1); a.shlr2(1); a.shlr(1)
    # ---- ms_rx: legge i byte nuovi della coda RX (max 64 per fire), raccoglie i SysEx, esegue i comandi ----
    def rx_v(off, nb):                                           # r0 = numero da nb byte da 7 bit a RXBUF+off (LSB prima)
        a.mov_imm(0, 0)
        for i in reversed(range(nb)):
            a.shll2(0); a.shll2(0); a.shll2(0); a.shll(0); m.imm32(RXBUF + off + i, 1); a.movb_ld(1, 2); a.extu_b(2, 2); a.or_rr(2, 0)
    def rp(v): a.mov_imm(v if v < 128 else v - 256, 0); a.movb_st(0, 10); a.add_imm(1, 10)
    a.deflabel('ms_rx'); a.stsl_pr(); rxx = m.newlabel('rxx')
    ld(m, REPLEN, 0); a.tst_rr(0, 0); m.bf_far(rxx)                                     # risposta in attesa: i comandi aspettano
    sti(m, 0, RXSRC)
    m.imm32(RXWR, 1); a.movl_ld(1, 9); ld(m, MYRD, 8)
    ri = m.newlabel('ri'); a.tst_rr(8, 8); a.bf_lbl(ri); a.mov_rm_rn(9, 8); a.deflabel(ri)         # prima volta: da qui in poi
    a.mov_imm(64, 11)
    rl2 = m.newlabel('rl2'); rdone = m.newlabel('rdone'); a.deflabel(rl2)
    a.cmpeq(9, 8); m.bt_far(rdone)
    a.movb_ld(8, 12); a.extu_b(12, 12)
    m.imm32(RXQ_END, 1); rw = m.newlabel('rw'); rw2 = m.newlabel('rw2'); a.cmpeq(1, 8); a.bf_lbl(rw); m.imm32(RXQ, 8); a.bra_lbl(rw2); a.nop()
    a.deflabel(rw); a.add_imm(1, 8); a.deflabel(rw2)
    a.movl_pool('ms_rxb', 2); a.jsr(2); a.nop()
    ld(m, REPLEN, 0); a.tst_rr(0, 0); m.bf_far(rdone)                                   # comando con risposta: basta per ora
    a.dt(11); m.bf_far(rl2)
    a.deflabel(rdone); st(m, 8, MYRD)
    m.pool_jump()
    # v9: stessi byte anche dalla coda RX della pipe USB
    ux = m.newlabel('ux')
    ld(m, REPLEN, 0); a.tst_rr(0, 0); m.bf_far(ux)
    sti(m, 1, RXSRC)
    a.movl_pool('ms_upipe', 2); a.jsr(2); a.nop(); a.tst_rr(0, 0); m.bt_far(ux)
    a.movl_st_dec(0, 15); a.movl_ld_disp(0, U_RXR, 8); a.movl_ld_disp(0, U_RXW, 9); a.mov_imm(64, 11)
    ul = m.newlabel('ul'); ue = m.newlabel('ue'); a.deflabel(ul)
    a.cmpeq(9, 8); m.bt_far(ue)
    a.movl_ld(15, 1); m.imm32(U_RX, 0); a.add_rr(0, 1); a.add_rr(8, 1); a.movb_ld(1, 12); a.extu_b(12, 12)
    a.add_imm(1, 8); m.imm32(U_RXSZ - 1, 0); a.and_rr(0, 8)
    a.movl_pool('ms_rxb', 2); a.jsr(2); a.nop()
    ld(m, REPLEN, 0); a.tst_rr(0, 0); m.bf_far(ue)
    a.dt(11); m.bf_far(ul)
    a.deflabel(ue); a.movl_ld_inc(15, 1); a.movl_st_disp(8, U_RXR, 1)
    a.deflabel(ux); a.deflabel(rxx); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    # ---- ms_rxb: r12 = un byte ricevuto (MIDI IN o USB): raccoglie i SysEx, a F7 esegue il comando. Preserva r8, r9, r11 ----
    a.deflabel('ms_rxb'); a.stsl_pr(); rnx = m.newlabel('rnx')
    m.imm32(0xF8, 1); a.cmphs(1, 12); m.bt_far(rnx)                                     # tempo reale: ignora
    m.imm32(0xF0, 1); a.cmpeq(1, 12); nf0 = m.newlabel('nf0'); a.bf_lbl(nf0); sti(m, 1, RXST); sti(m, 0, RXN); a.movl_pool(rnx, 2); a.jmp(2); a.nop()
    a.deflabel(nf0)
    m.imm32(0xF7, 1); a.cmpeq(1, 12); nf7 = m.newlabel('nf7'); a.bf_lbl(nf7)
    ld(m, RXST, 0); a.tst_rr(0, 0); sti(m, 0, RXST); m.bt_far(rnx)
    a.movl_st_dec(8, 15); a.movl_st_dec(9, 15); a.movl_st_dec(11, 15)
    a.movl_pool('ms_cmd', 2); a.jsr(2); a.nop()
    a.movl_ld_inc(15, 11); a.movl_ld_inc(15, 9); a.movl_ld_inc(15, 8)
    a.movl_pool(rnx, 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(nf7)
    a.mov_rm_rn(12, 0); a.and_imm(0x80); a.tst_rr(0, 0); n80 = m.newlabel('n80'); a.bt_lbl(n80); sti(m, 0, RXST)                  # altro byte di stato: SysEx interrotto
    a.movl_pool(rnx, 2); a.jmp(2); a.nop()
    a.deflabel(n80)
    ld(m, RXST, 0); a.tst_rr(0, 0); m.bt_far(rnx)
    ld(m, RXN, 2); a.mov_imm(RXMAX, 0); a.cmphs(0, 2); m.bt_far(rnx)
    m.imm32(RXBUF, 1); a.add_rr(2, 1); a.movb_st(12, 1); a.add_imm(1, 2); st(m, 2, RXN)
    a.deflabel(rnx); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    # ---- ms_cmd: RXBUF[0..RXN) = 7D cmd id ...; risposta in REPBUF/REPLEN (una alla volta) ----
    a.deflabel('ms_cmd'); a.stsl_pr(); cx = m.newlabel('cx')
    ld(m, REPLEN, 0); a.tst_rr(0, 0); m.bf_far(cx)                                       # risposta precedente in attesa
    ld(m, RXN, 0); a.mov_imm(3, 1); a.cmpge(1, 0); m.bf_far(cx)
    m.imm32(RXBUF, 1); a.movb_ld(1, 0); a.extu_b(0, 0); a.mov_imm(0x7D, 2); a.cmpeq(2, 0); m.bf_far(cx)
    m.imm32(RXBUF + 1, 1); a.movb_ld(1, 13); a.extu_b(13, 13); m.imm32(RXBUF + 2, 1); a.movb_ld(1, 14); a.extu_b(14, 14)   # r13 cmd, r14 id
    m.imm32(REPBUF, 10); rp(0xF0); rp(0x7D); a.mov_rm_rn(13, 0); a.add_imm(1, 0); a.movb_st(0, 10); a.add_imm(1, 10); a.movb_st(14, 10); a.add_imm(1, 10)
    c12 = m.newlabel('c12'); c14 = m.newlabel('c14'); c16 = m.newlabel('c16'); cend = m.newlabel('cend')
    a.mov_imm(0x12, 0); a.cmpeq(0, 13); m.bt_far(c12); a.mov_imm(0x14, 0); a.cmpeq(0, 13); m.bt_far(c14)
    a.mov_imm(0x16, 0); a.cmpeq(0, 13); m.bt_far(c16)
    c18 = m.newlabel('c18'); a.mov_imm(0x18, 0); a.cmpeq(0, 13); m.bt_far(c18)
    a.mov_imm(0x40, 0); a.cmpeq(0, 13); n40 = m.newlabel('n40'); a.bf_lbl(n40); a.movl_pool('ms_act', 2); a.jmp(2); a.nop()   # lontano: salto assoluto
    a.deflabel(n40)
    m.pool_jump()
    npr = m.newlabel('npr'); a.mov_imm(PARAM_OP, 0); a.cmpeq(0, 13); a.bf_lbl(npr)        # v20: PARAM_OP
    a.movl_pool('ms_prm', 2); a.jmp(2); a.nop()
    a.deflabel(npr)
    nus = m.newlabel('nus'); a.mov_imm(USB_OP, 0); a.cmpeq(0, 13); a.bf_lbl(nus)          # v16: USB_OP
    a.movl_pool('ms_usb', 2); a.jmp(2); a.nop()
    a.deflabel(nus)
    nk7 = m.newlabel('nk7'); a.mov_imm(PEEK7, 0); a.cmpeq(0, 13); a.bf_lbl(nk7)          # v18: PEEK7
    a.movl_pool('ms_pk7', 2); a.jmp(2); a.nop()
    a.deflabel(nk7)
    nhs = m.newlabel('nhs'); a.mov_imm(HASH, 0); a.cmpeq(0, 13); a.bf_lbl(nhs)           # v18: HASH
    a.movl_pool('ms_hash', 2); a.jmp(2); a.nop()
    a.deflabel(nhs)
    ndp = m.newlabel('ndp'); a.mov_imm(SEQ_DUMP, 0); a.cmpeq(0, 13); a.bf_lbl(ndp)       # v19: SEQ_DUMP
    a.movl_pool('ms_dump', 2); a.jmp(2); a.nop()
    a.deflabel(ndp)
    ntk = m.newlabel('ntk'); a.mov_imm(TRACK_OP, 0); a.cmpeq(0, 13); a.bf_lbl(ntk)        # v15: TRACK_OP
    a.movl_pool('ms_trk', 2); a.jmp(2); a.nop()
    a.deflabel(ntk)
    nsq = m.newlabel('nsq'); a.mov_imm(SEQ_OP, 0); a.cmpeq(0, 13); a.bf_lbl(nsq)          # v14: SEQ_OP
    a.movl_pool('ms_seq', 2); a.jmp(2); a.nop()
    a.deflabel(nsq)
    nnt = m.newlabel('nnt'); ynt = m.newlabel('ynt')                                    # v13: NOTE_ADD / DEL / MOVE
    for c_ in (NOTE_ADD, NOTE_DEL, NOTE_MOVE): a.mov_imm(c_, 0); a.cmpeq(0, 13); a.bt_lbl(ynt)
    a.bra_lbl(nnt); a.nop()
    a.deflabel(ynt); a.movl_pool('ms_note', 2); a.jmp(2); a.nop()
    a.deflabel(nnt)
    a.mov_imm(0x10, 0); a.cmpeq(0, 13); m.bf_far(cx)
    rp(VER); a.movl_pool(cend, 2); a.jmp(2); a.nop()
    m.pool_jump()
    # PEEK: n byte da addr -> 2n nibble
    a.deflabel(c12)
    rx_v(3, 5); a.mov_rm_rn(0, 11); m.imm32(RXBUF + 8, 1); a.movb_ld(1, 12); a.extu_b(12, 12)
    a.mov_imm(32, 0); pk1 = m.newlabel('pk1'); a.cmphs(0, 12); a.bf_lbl(pk1); a.mov_rm_rn(0, 12); a.deflabel(pk1)  # n >= 32 -> 32
    a.movb_st(12, 10); a.add_imm(1, 10)
    pkl = m.newlabel('pkl'); pke = m.newlabel('pke'); a.tst_rr(12, 12); a.bt_lbl(pke)
    a.deflabel(pkl); a.movb_ld(11, 2); a.add_imm(1, 11)
    a.mov_rm_rn(2, 0); a.shlr2(0); a.shlr2(0); a.and_imm(15); a.movb_st(0, 10); a.add_imm(1, 10)
    a.mov_rm_rn(2, 0); a.and_imm(15); a.movb_st(0, 10); a.add_imm(1, 10)
    a.dt(12); a.bf_lbl(pkl)
    a.deflabel(pke); a.movl_pool(cend, 2); a.jmp(2); a.nop()
    m.pool_jump()
    # POKE: n byte (2n nibble da RXBUF+9) -> addr
    a.deflabel(c14)
    rx_v(3, 5); a.mov_rm_rn(0, 11); m.imm32(RXBUF + 8, 1); a.movb_ld(1, 12); a.extu_b(12, 12)
    ld(m, RXN, 0); a.add_imm(-9, 0); a.shlr(0); po1 = m.newlabel('po1'); a.cmphs(12, 0); a.bt_lbl(po1); a.mov_rm_rn(0, 12); a.deflabel(po1)   # n <= (RXN-9)/2
    m.imm32(RXBUF + 9, 3)
    pol = m.newlabel('pol'); poe = m.newlabel('poe'); a.tst_rr(12, 12); a.bt_lbl(poe)
    a.deflabel(pol); a.movb_ld(3, 0); a.add_imm(1, 3); a.shll2(0); a.shll2(0); a.movb_ld(3, 2); a.add_imm(1, 3); a.and_imm(0xF0)
    a.mov_rm_rn(2, 1); a.mov_rm_rn(0, 2); a.mov_rm_rn(1, 0); a.and_imm(15); a.or_rr(2, 0); a.movb_st(0, 11); a.add_imm(1, 11)
    a.dt(12); a.bf_lbl(pol)
    a.deflabel(poe); a.movl_pool(cend, 2); a.jmp(2); a.nop()
    m.pool_jump()
    # EVENT: post_event dell'OS
    a.deflabel(c16)
    a.movl_st_dec(10, 15)
    rx_v(3, 2); a.mov_rm_rn(0, 11); rx_v(5, 2); a.shll16(0); a.extu_w(11, 11); a.or_rr(0, 11)   # r11 = type | code<<16
    rx_v(7, 5); a.mov_rm_rn(0, 12)                                                      # r12 = data
    a.add_imm(-8, 15); a.movl_st(11, 15); a.movl_st_disp(12, 4, 15)
    m.imm32(_EVQ, 4); a.mov_rm_rn(15, 5); m.imm32(OS_POST_EVENT, 2); a.jsr(2); a.nop()
    a.add_imm(8, 15); a.movl_ld_inc(15, 10)
    a.movl_pool(cend, 2); a.jmp(2); a.nop()                                              # v11: prima finiva dentro CAPS
    m.pool_jump()
    # CAPS: proto 1, viste vive {vista, ver}, chk
    a.deflabel(c18)
    m.imm32(FRAMES, 1); a.movl_ld(1, 0); a.or_imm(1); st(m, 0, SUBF)                      # v11: app collegata (mai 0)
    rp(1); a.mov_rm_rn(10, 12); a.add_imm(1, 10); a.mov_imm(0, 11)                         # r12 = posto del conteggio
    a.movl_pool('ms_vbox', 2); a.jsr(2); a.nop(); a.tst_rr(0, 0); cpe_ = m.newlabel('cpe'); m.bt_far(cpe_)
    a.mov_rm_rn(0, 5); a.mov_imm(1, 7)
    cpl_ = m.newlabel('cpl'); cpn_ = m.newlabel('cpn'); a.deflabel(cpl_)
    a.mov_rm_rn(7, 4); a.shll8(4); a.shll2(4); a.add_rr(5, 4)
    a.movl_pool('ms_valive', 2); a.jsr(2); a.nop(); a.tst_rr(0, 0); a.bf_lbl(cpn_)
    a.movb_st(7, 10); a.add_imm(1, 10); a.movl_ld_disp(4, V_VER, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.add_imm(1, 11)
    a.deflabel(cpn_); a.add_imm(1, 7); a.mov_imm(VBOX_N, 0); a.cmpeq(0, 7); a.bf_lbl(cpl_)
    m.pool_jump()
    a.deflabel(cpe_); a.movb_st(11, 12)
    a.deflabel('ms_chk')
    m.imm32(REPBUF + 2, 1); a.mov_imm(0, 2)                                                 # chk = XOR da 0x19 (0x41) in poi
    cxl = m.newlabel('cxl'); cxe = m.newlabel('cxe'); a.deflabel(cxl); a.cmpeq(10, 1); a.bt_lbl(cxe)
    a.movb_ld(1, 0); a.xor_rr(0, 2); a.add_imm(1, 1); a.bra_lbl(cxl); a.nop()
    a.deflabel(cxe); a.mov_rm_rn(2, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.deflabel(cend); rp(0xF7)
    m.imm32(REPBUF, 0); a.sub(0, 10); st(m, 10, REPLEN)
    ld(m, RXSRC, 0); st(m, 0, REPSRC)
    a.deflabel(cx); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    a.deflabel('ms_maint'); a.stsl_pr()
    # risposta del telecomando in attesa: appena c'e' posto, alla porta della domanda (non conta come turno)
    ld(m, REPLEN, 5); a.tst_rr(5, 5); nrp = m.newlabel('nrp'); m.bt_far(nrp)
    m.imm32(REPBUF, 4); ld(m, REPSRC, 0); a.tst_rr(0, 0); rpd = m.newlabel('rpd'); rpk = m.newlabel('rpk'); a.bt_lbl(rpd)
    call(m, 'ms_usbpush'); a.tst_rr(0, 0); m.bt_far(nrp); a.bra_lbl(rpk); a.nop()         # -1 = USB spento: risposta scartata
    a.deflabel(rpd); call(m, 'ms_dinsend'); a.tst_rr(0, 0); m.bt_far(nrp)
    a.deflabel(rpk); sti(m, 0, REPLEN)
    a.deflabel(nrp)
    call(m, 'ms_rx')
    call(m, 'ms_ukey'); m.pool_jump()                                                     # v21: DO IT ends USB mode
    ld(m, REPLEN, 5); a.tst_rr(5, 5); nrq = m.newlabel('nrq'); m.bt_far(nrq)              # risposta nuova: subito se c'e' posto
    m.imm32(REPBUF, 4); ld(m, REPSRC, 0); a.tst_rr(0, 0); rqd = m.newlabel('rqd'); rqk = m.newlabel('rqk'); a.bt_lbl(rqd)
    call(m, 'ms_usbpush'); a.tst_rr(0, 0); m.bt_far(nrq); a.bra_lbl(rqk); a.nop()
    a.deflabel(rqd); call(m, 'ms_dinsend'); a.tst_rr(0, 0); m.bt_far(nrq)
    a.deflabel(rqk); sti(m, 0, REPLEN)
    a.deflabel(nrq)
    m.imm32(ONS, 1); a.movb_ld(1, 0); a.tst_imm(0xFF); m.bt_far('ms_mx')
    a.movl_pool('ms_sys', 2); a.jsr(2); a.nop()                                           # v11: viste di sistema
    # 1) sample corrente: r8 = blocco, r9 = lunghezza, r10 = nome (4 byte); cambiato -> nuovo sig, picchi da rifare
    m.imm32(MGR + 8, 1); a.movl_ld(1, 8); a.mov_imm(0, 9); a.mov_imm(0, 10)
    nos = m.newlabel('nos'); a.tst_rr(8, 8); a.bt_lbl(nos); a.movl_ld_disp(8, 0x18, 9); a.movl_ld_disp(8, 4, 10); a.deflabel(nos)
    chg = m.newlabel('chg'); same = m.newlabel('same')
    ld(m, CBLK, 0); a.cmpeq(8, 0); a.bf_lbl(chg); ld(m, CLEN, 0); a.cmpeq(9, 0); a.bf_lbl(chg)
    ld(m, CNAME, 0); a.cmpeq(10, 0); a.bt_lbl(same)
    a.deflabel(chg); st(m, 8, CBLK); st(m, 9, CLEN); st(m, 10, CNAME)
    ld(m, SIG, 0); a.add_imm(1, 0); a.and_imm(0x7F); st(m, 0, SIG); sti(m, 0, READY); sti(m, 0, WSENT)
    a.deflabel(same)
    m.pool_jump()
    # 2) picchi: CPF colonne per fire (r11 = colonna)
    cdone = m.newlabel('cdone')
    a.tst_rr(8, 8); m.bt_far(cdone)
    ld(m, READY, 11); m.imm32(NCOL, 1); a.cmphs(1, 11); m.bt_far(cdone)
    a.mov_imm(CPF, 13)
    cl = m.newlabel('cl'); a.deflabel(cl)
    a.mov_rm_rn(11, 0); a.mul_l(9, 0); a.sts_macl(0); a.shlr8(0)                       # a = c*len >> 8
    a.mov_rm_rn(11, 1); a.add_imm(1, 1); a.mul_l(9, 1); a.sts_macl(1); a.shlr8(1)        # b
    a.sub(0, 1)                                                                          # r1 = n
    a.mov_rm_rn(1, 3); a.shlr2(3); a.shlr2(3); a.shlr(3); s1 = m.newlabel('s1'); a.tst_rr(3, 3); a.bf_lbl(s1); a.mov_imm(1, 3); a.deflabel(s1)
    a.shll(3)                                                                            # r3 = passo in byte
    a.mov_imm(RPC, 5); c32 = m.newlabel('c32'); a.cmphs(5, 1); a.bt_lbl(c32); a.mov_rm_rn(1, 5); a.deflabel(c32)   # r5 = min(n, 32)
    a.shll(0); a.add_rr(8, 0); m.imm32(0x100, 6); a.add_rr(0, 6)                         # r6 = &L[a]
    a.mov_imm(0, 7); pz = m.newlabel('pz'); a.tst_rr(5, 5); a.bt_lbl(pz)
    rl = m.newlabel('rl'); a.deflabel(rl)
    a.movw_ld(6, 0); ab = m.newlabel('ab'); a.cmppz(0); a.bt_lbl(ab); a.neg(0, 0); a.deflabel(ab)
    mx_ = m.newlabel('mx'); a.cmpgt(7, 0); a.bf_lbl(mx_); a.mov_rm_rn(0, 7); a.deflabel(mx_)
    a.add_rr(3, 6); a.dt(5); a.bf_lbl(rl)
    a.deflabel(pz)
    a.shlr8(7); a.mov_imm(127, 0); c7 = m.newlabel('c7'); a.cmpgt(0, 7); a.bf_lbl(c7); a.mov_rm_rn(0, 7); a.deflabel(c7)
    m.imm32(PEAKS, 1); a.add_rr(11, 1); a.movb_st(7, 1)
    a.add_imm(1, 11); a.dt(13); m.bf_far(cl)
    st(m, 11, READY)
    a.deflabel(cdone)
    m.pool_jump()
    # 3) ascolto cambiato: subito (r14 = frame)
    m.imm32(FRAMES, 1); a.movl_ld(1, 14)
    call(m, 'ms_mbox'); a.tst_rr(0, 0); npl = m.newlabel('npl'); m.bt_far(npl)
    m.imm32(MBOX_PLAY, 12); a.add_rr(0, 12); a.movl_ld_disp(12, 16, 13); ld(m, PSEQ, 0); a.cmpeq(13, 0); m.bt_far(npl)
    m.imm32(BUF, 10)
    putc(0xF0); putc(0x7D); putc(0x05); ld(m, SIG, 2); a.movb_st(2, 10); a.add_imm(1, 10)
    a.mov_rm_rn(13, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_ld(12, 0); a.and_imm(1); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_ld_disp(12, 4, 0); a.add_imm(1, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movl_ld_disp(12, 8, 2); v35(2); a.movl_ld_disp(12, 12, 2); v35(2); putc(0xF7)
    m.imm32(BUF, 4); a.mov_imm(PKT_P, 5); call(m, 'ms_send'); a.tst_rr(0, 0); m.bt_far('ms_full')
    st(m, 13, PSEQ); a.movl_pool('ms_ok', 2); a.jmp(2); a.nop()
    m.pool_jump()
    a.deflabel(npl)
    # 4) e' ora di un pacchetto?
    ld(m, LASTF, 0); a.mov_rm_rn(14, 2); a.sub(0, 2)
    m.imm32(SLOT, 1); a.cmphs(1, 2); m.bf_far('ms_mx')
    # chi e' in attesa: r11 bit0 trim, bit1 wave, bit2 display.  r12 = start, r13 = end
    a.mov_imm(0, 11); a.mov_imm(0, 12); a.mov_imm(0, 13)
    ns = m.newlabel('ns'); a.tst_rr(8, 8); a.bt_lbl(ns); a.movl_ld_disp(8, 0x20, 12); a.movl_ld_disp(8, 0x24, 13); a.deflabel(ns)
    tp = m.newlabel('tp'); tn = m.newlabel('tn')
    ld(m, TS, 0); a.cmpeq(12, 0); a.bf_lbl(tp); ld(m, TE, 0); a.cmpeq(13, 0); a.bf_lbl(tp); ld(m, TL, 0); a.cmpeq(9, 0); a.bf_lbl(tp)
    ld(m, SIG, 2); ld(m, TSIG, 0); a.cmpeq(2, 0); a.bf_lbl(tp)
    ld(m, TRIMF, 0); a.mov_rm_rn(14, 2); a.sub(0, 2); m.imm32(KEEP, 1); a.cmphs(1, 2); a.bf_lbl(tn)
    a.deflabel(tp); a.mov_imm(1, 11)
    a.deflabel(tn)
    m.pool_jump()
    # forma d'onda: tutta mandata e vecchia di WKEEP -> di nuovo; chunk pronto -> in attesa
    wn = m.newlabel('wn'); wk = m.newlabel('wk')
    ld(m, WSENT, 0); a.mov_imm(8, 1); a.cmpeq(1, 0); a.bf_lbl(wk)
    ld(m, WAVEF, 0); a.mov_rm_rn(14, 2); a.sub(0, 2); m.imm32(WKEEP, 1); a.cmphs(1, 2); a.bf_lbl(wn); sti(m, 0, WSENT)
    a.deflabel(wk)
    ld(m, WSENT, 0); a.shll2(0); a.shll2(0); a.shll(0); a.add_imm(32, 0); ld(m, READY, 2); a.cmphs(0, 2); a.bf_lbl(wn)   # READY >= 32*(k+1)
    a.mov_rm_rn(11, 0); a.or_imm(2); a.mov_rm_rn(0, 11)
    a.deflabel(wn)
    m.pool_jump()
    # display: cambiato (e >= DGAP) o vecchio di KEEP
    dn = m.newlabel('dn'); dp = m.newlabel('dp')
    ld(m, DISPF, 0); a.mov_rm_rn(14, 2); a.sub(0, 2)
    m.imm32(KEEP, 1); a.cmphs(1, 2); a.bt_lbl(dp)
    m.imm32(DGAP, 1); a.cmphs(1, 2); m.bf_far(dn)
    m.imm32(LCD_CUR, 1); a.movw_ld(1, 0); ld(m, LASTCUR, 1); a.cmpeq(1, 0); a.bf_lbl(dp)   # cursore spostato
    m.imm32(LCD_SHADOW, 4); m.imm32(LAST, 5); a.mov_imm(32, 6)
    cc = m.newlabel('cc'); a.deflabel(cc)
    a.movb_ld(4, 0); a.movb_ld(5, 1); a.cmpeq(0, 1); a.bf_lbl(dp); a.add_imm(1, 4); a.add_imm(1, 5); a.dt(6); a.bf_lbl(cc)
    a.bra_lbl(dn); a.nop()
    a.deflabel(dp); a.mov_rm_rn(11, 0); a.or_imm(4); a.mov_rm_rn(0, 11)
    a.deflabel(dn)
    m.pool_jump()
    # tagli: invio in corso, cassetta cambiata (seq) o tagli presenti vecchi di WKEEP
    cpn = m.newlabel('cpn'); cpy = m.newlabel('cpy')
    ld(m, CACT, 0); a.tst_rr(0, 0); a.bf_lbl(cpy)
    call(m, 'ms_mbox'); a.tst_rr(0, 0); sq = m.newlabel('sq'); a.bt_lbl(sq); a.movl_ld_disp(0, 4, 0); a.deflabel(sq)   # r0 = seq (0 senza cassetta)
    ld(m, MBSEQ, 2); a.cmpeq(2, 0); a.bf_lbl(cpy)
    ld(m, CN, 0); a.tst_rr(0, 0); a.bt_lbl(cpn)
    ld(m, CHOPF, 0); a.mov_rm_rn(14, 2); a.sub(0, 2); m.imm32(WKEEP, 1); a.cmphs(1, 2); a.bf_lbl(cpn)
    a.deflabel(cpy); a.mov_rm_rn(11, 0); a.or_imm(8); a.mov_rm_rn(0, 11)
    a.deflabel(cpn)
    # viste: invio in corso o una vista da mandare
    vpn = m.newlabel('vpn'); vpy = m.newlabel('vpy')
    ld(m, VACT, 0); a.tst_rr(0, 0); a.bf_lbl(vpy)
    call(m, 'ms_vfind'); a.tst_rr(0, 0); a.bt_lbl(vpn); st(m, 0, VNEXT)
    a.deflabel(vpy); a.mov_rm_rn(11, 0); a.or_imm(16); a.mov_rm_rn(0, 11)
    a.deflabel(vpn)
    a.tst_rr(11, 11); m.bt_far('ms_mx')
    m.pool_jump()
    # a turno: dopo l'ultimo tipo mandato, il primo in attesa
    ld(m, RR, 0); a.mov_imm(8, 5)
    rr = m.newlabel('rr'); pk = m.newlabel('pk'); a.deflabel(rr)
    a.add_imm(1, 0); a.and_imm(7)
    a.mov_imm(1, 2); a.shad(0, 2); a.tst_rr(2, 11); a.bf_lbl(pk); a.dt(5); a.bf_lbl(rr)
    a.deflabel(pk); st(m, 0, RR)
    m.imm32(BUF, 10)
    kw = m.newlabel('kw'); kd = m.newlabel('kd'); kc = m.newlabel('kc')
    a.mov_imm(1, 1); a.cmpeq(1, 0); m.bt_far(kw); a.mov_imm(2, 1); a.cmpeq(1, 0); m.bt_far(kd); a.mov_imm(3, 1); a.cmpeq(1, 0); m.bt_far(kc)
    kv = m.newlabel('kv'); a.mov_imm(4, 1); a.cmpeq(1, 0); m.bt_far(kv)
    # -- TRIM --
    putc(0xF0); putc(0x7D); putc(0x03); ld(m, SIG, 2); a.movb_st(2, 10); a.add_imm(1, 10)
    v35(9); v35(12); v35(13); putc(0xF7)
    m.imm32(BUF, 4); a.mov_imm(PKT_T, 5); call(m, 'ms_send'); a.tst_rr(0, 0); m.bt_far('ms_full')
    st(m, 9, TL); st(m, 12, TS); st(m, 13, TE); ld(m, SIG, 0); st(m, 0, TSIG); st(m, 14, TRIMF)
    a.movl_pool('ms_ok', 2); a.jmp(2); a.nop()
    m.pool_jump()
    # -- WAVE --
    a.deflabel(kw)
    putc(0xF0); putc(0x7D); putc(0x02); ld(m, SIG, 2); a.movb_st(2, 10); a.add_imm(1, 10)
    ld(m, WSENT, 2); a.movb_st(2, 10); a.add_imm(1, 10)
    a.shll2(2); a.shll2(2); a.shll(2); m.imm32(PEAKS, 1); a.add_rr(1, 2); a.mov_imm(32, 5)
    wl = m.newlabel('wl'); a.deflabel(wl); a.movb_ld(2, 0); a.add_imm(1, 2); a.movb_st(0, 10); a.add_imm(1, 10); a.dt(5); a.bf_lbl(wl)
    putc(0xF7)
    m.imm32(BUF, 4); a.mov_imm(PKT_W, 5); call(m, 'ms_send'); a.tst_rr(0, 0); m.bt_far('ms_full')
    ld(m, WSENT, 0); a.add_imm(1, 0); st(m, 0, WSENT); st(m, 14, WAVEF)
    a.movl_pool('ms_ok', 2); a.jmp(2); a.nop()
    m.pool_jump()
    # -- DISPLAY --
    a.deflabel(kd)
    putc(0xF0); putc(0x7D); putc(0x01); ld(m, SEQ, 2); a.movb_st(2, 10); a.add_imm(1, 10)
    m.imm32(LCD_CUR, 1); a.movw_ld(1, 3); st(m, 3, LASTCUR); a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    m.imm32(LCD_SHADOW, 4); a.mov_imm(32, 5)
    pl = m.newlabel('pl'); a.deflabel(pl)
    a.movb_ld(4, 0); a.mov_rm_rn(0, 3); a.and_imm(0x80); a.tst_rr(0, 0); hi = m.newlabel('hi'); a.bt_lbl(hi); a.mov_imm(0x7F, 3); a.deflabel(hi)
    a.mov_rm_rn(3, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10); a.add_imm(1, 4); a.dt(5); a.bf_lbl(pl)
    putc(0xF7)
    m.imm32(BUF, 4); a.mov_imm(PKT_D, 5); call(m, 'ms_send'); a.tst_rr(0, 0); m.bt_far('ms_full')
    m.imm32(LCD_SHADOW, 4); m.imm32(LAST, 5); a.mov_imm(32, 6)                         # LAST = mandato (stesso fire: identico)
    cp = m.newlabel('cp'); a.deflabel(cp); a.movb_ld(4, 0); a.movb_st(0, 5); a.add_imm(1, 4); a.add_imm(1, 5); a.dt(6); a.bf_lbl(cp)
    ld(m, SEQ, 0); a.add_imm(1, 0); a.and_imm(0x7F); st(m, 0, SEQ); st(m, 14, DISPF)
    a.movl_pool('ms_ok', 2); a.jmp(2); a.nop()
    m.pool_jump()
    # -- CHOP: a inizio invio fotografa seq e n (0 se cassetta assente / tool chiuso / altro sample / altro tipo) --
    a.deflabel(kc)
    call(m, 'ms_mbox'); a.mov_rm_rn(0, 12)                                              # r12 = cassetta (o 0)
    ld(m, CACT, 0); a.tst_rr(0, 0); cs0 = m.newlabel('cs0'); m.bf_far(cs0)
    a.mov_imm(0, 13); a.mov_imm(0, 2); cz = m.newlabel('cz'); a.tst_rr(12, 12); m.bt_far(cz)
    a.movl_ld_disp(12, 4, 2)                                                             # seq
    a.movl_ld_disp(12, 8, 0); a.mov_imm(1, 1); a.cmpeq(1, 0); m.bf_far(cz)                                         # tipo 1 = tagli
    a.movl_ld_disp(12, 0x14, 0); a.tst_rr(0, 0); m.bt_far(cz)                            # tool aperto
    a.movl_ld_disp(12, 0xC, 0); a.cmpeq(8, 0); m.bf_far(cz)                              # stesso sample
    a.movl_ld_disp(12, 0x10, 13); a.mov_imm(MBOX_MAXN, 0); a.cmphs(0, 13); m.bf_far(cz); a.mov_rm_rn(0, 13)   # n (oltre 48 -> 48)
    a.deflabel(cz)
    st(m, 2, MBSEQ); st(m, 13, CN); sti(m, 0, CPART); sti(m, 1, CACT)
    a.deflabel(cs0)
    ld(m, CPART, 9); ld(m, CN, 13)
    a.mov_rm_rn(9, 3); a.shll2(3); a.mov_rm_rn(3, 0); a.add_rr(3, 3); a.add_rr(0, 3)      # r3 = 12*parte
    a.mov_rm_rn(13, 11); a.sub(3, 11); a.mov_imm(CPP, 0); ck = m.newlabel('ck'); a.cmpgt(0, 11); a.bf_lbl(ck); a.mov_rm_rn(0, 11); a.deflabel(ck)   # r11 = k
    ck0 = m.newlabel('ck0'); a.cmppz(11); a.bt_lbl(ck0); a.mov_imm(0, 11); a.deflabel(ck0)
    putc(0xF0); putc(0x7D); putc(0x04); ld(m, SIG, 2); a.movb_st(2, 10); a.add_imm(1, 10)
    ld(m, MBSEQ, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movb_st(9, 10); a.add_imm(1, 10); a.movb_st(13, 10); a.add_imm(1, 10); a.movb_st(11, 10); a.add_imm(1, 10)
    a.shll2(3); a.add_rr(12, 3); a.add_imm(0x20, 3); a.mov_rm_rn(11, 6)                   # r3 = &pos[12*parte]
    cpl = m.newlabel('cpl'); cpe = m.newlabel('cpe'); a.tst_rr(6, 6); a.bt_lbl(cpe)
    a.deflabel(cpl); a.movl_ld(3, 7); a.add_imm(4, 3)
    a.mov_rm_rn(7, 1)
    for _ in range(4):
        a.mov_rm_rn(1, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10); a.shlr2(1); a.shlr2(1); a.shlr2(1); a.shlr(1)
    a.dt(6); a.bf_lbl(cpl)
    a.deflabel(cpe); putc(0xF7)
    m.imm32(BUF, 4); a.mov_rm_rn(10, 5); a.sub(4, 5); call(m, 'ms_send'); a.tst_rr(0, 0); m.bt_far('ms_full')
    a.add_imm(1, 9); st(m, 9, CPART)
    a.mov_rm_rn(9, 3); a.shll2(3); a.mov_rm_rn(3, 0); a.add_rr(3, 3); a.add_rr(0, 3)
    cdn = m.newlabel('cdn'); a.cmphs(13, 3); a.bf_lbl(cdn)                               # 12*parte >= n: finito
    sti(m, 0, CACT); st(m, 14, CHOPF)
    a.deflabel(cdn)
    a.movl_pool('ms_ok', 2); a.jmp(2); a.nop()
    m.pool_jump()
    # -- VIEW: una parte della vista VCUR --
    a.deflabel(kv)
    call(m, 'ms_vbox'); a.mov_rm_rn(0, 12); a.tst_rr(12, 12); vok = m.newlabel('vok'); a.bf_lbl(vok)
    sti(m, 0, VACT); a.movl_pool('ms_mx', 2); a.jmp(2); a.nop()
    a.deflabel(vok)
    ld(m, VACT, 0); a.tst_rr(0, 0); vgo = m.newlabel('vgo'); m.bf_far(vgo)
    ld(m, VNEXT, 0); st(m, 0, VCUR); sti(m, 0, VPART); sti(m, 1, VACT)
    a.shll8(0); a.shll2(0); a.add_rr(12, 0); a.movl_ld_disp(0, V_SEQ, 1); st(m, 1, VSEQ)
    m.pool_jump()
    a.deflabel(vgo)
    ld(m, VCUR, 13); a.mov_rm_rn(13, 11); a.shll8(11); a.shll2(11); a.add_rr(12, 11)        # r11 = casella
    a.movl_ld_disp(11, V_SEQ, 0); ld(m, VSEQ, 1); a.cmpeq(1, 0); vsm = m.newlabel('vsm'); a.bt_lbl(vsm)
    st(m, 0, VSEQ); sti(m, 0, VPART)                                                    # cambiato a meta': da capo
    a.deflabel(vsm)
    a.movl_ld_disp(11, V_LEN, 9); m.imm32(V_PAYMAX, 0); a.cmphs(0, 9); vlc = m.newlabel('vlc'); a.bf_lbl(vlc); a.mov_rm_rn(0, 9); a.deflabel(vlc)
    a.mov_rm_rn(9, 4); a.add_imm(VPART_B - 1, 4); a.mov_imm(VPART_B, 5); pg._hcall(m, '__udiv')
    vn1 = m.newlabel('vn1'); a.tst_rr(0, 0); a.bf_lbl(vn1); a.mov_imm(1, 0); a.deflabel(vn1); st(m, 0, VNPS)   # parti (>= 1)
    m.pool_jump()
    ld(m, VPART, 6); a.mov_rm_rn(6, 3); a.mov_imm(VPART_B, 0); a.mul_l(0, 3); a.sts_macl(3)   # r3 = offset
    a.mov_rm_rn(9, 5); a.sub(3, 5); a.mov_imm(VPART_B, 0); vk1 = m.newlabel('vk1'); a.cmpgt(0, 5); a.bf_lbl(vk1); a.mov_rm_rn(0, 5); a.deflabel(vk1)
    vk2 = m.newlabel('vk2'); a.cmppz(5); a.bt_lbl(vk2); a.mov_imm(0, 5); a.deflabel(vk2)   # r5 = byte di questa parte
    m.imm32(BUF, 10)
    putc(0xF0); putc(0x7D); putc(0x30); a.movb_st(13, 10); a.add_imm(1, 10)
    a.movl_ld_disp(11, V_VER, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    ld(m, VSEQ, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10)
    a.movb_st(6, 10); a.add_imm(1, 10); ld(m, VNPS, 0); a.movb_st(0, 10); a.add_imm(1, 10)
    a.mov_rm_rn(11, 4); a.add_imm(V_PAY, 4); a.add_rr(3, 4)                                # r4 = sorgente
    m.pool_jump()
    # packed7
    pgl = m.newlabel('pgl'); pge = m.newlabel('pge'); a.deflabel(pgl); a.tst_rr(5, 5); m.bt_far(pge)
    a.mov_rm_rn(10, 12); a.add_imm(1, 10); a.mov_imm(0, 3); a.mov_imm(1, 1); a.mov_imm(7, 2)   # r12 = byte alto, r1 = bit
    pbl = m.newlabel('pbl'); pbe = m.newlabel('pbe'); a.deflabel(pbl)
    a.movb_ld(4, 0); a.add_imm(1, 4); a.tst_imm(0x80); hb = m.newlabel('hb'); a.bt_lbl(hb); a.or_rr(1, 3); a.deflabel(hb)
    a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10); a.shll(1)
    a.dt(5); a.bt_lbl(pbe); a.dt(2); a.bf_lbl(pbl)
    a.deflabel(pbe); a.movb_st(3, 12); a.bra_lbl(pgl); a.nop()
    a.deflabel(pge)
    m.imm32(BUF + 2, 1); a.mov_imm(0, 2)                                                    # chk = XOR da 0x30 in poi
    vxl = m.newlabel('vxl'); vxe = m.newlabel('vxe'); a.deflabel(vxl); a.cmpeq(10, 1); a.bt_lbl(vxe)
    a.movb_ld(1, 0); a.xor_rr(0, 2); a.add_imm(1, 1); a.bra_lbl(vxl); a.nop()
    a.deflabel(vxe); a.mov_rm_rn(2, 0); a.and_imm(0x7F); a.movb_st(0, 10); a.add_imm(1, 10); putc(0xF7)
    m.pool_jump()
    m.imm32(BUF, 4); a.mov_rm_rn(10, 5); a.sub(4, 5); call(m, 'ms_send'); a.tst_rr(0, 0); m.bt_far('ms_full')
    ld(m, VPART, 0); a.add_imm(1, 0); st(m, 0, VPART); ld(m, VNPS, 1); a.cmphs(1, 0); vnd = m.newlabel('vnd'); a.bf_lbl(vnd)
    sti(m, 0, VACT); ld(m, VSEQ, 0); m.imm32(VSENT, 1); a.mov_rm_rn(13, 2); a.shll2(2); a.add_rr(2, 1); a.movl_st(0, 1)
    a.deflabel(vnd)
    a.deflabel('ms_ok'); st(m, 14, LASTF); ld(m, SENT, 0); a.add_imm(1, 0); st(m, 0, SENT)
    a.bra_lbl('ms_mx'); a.nop()
    a.deflabel('ms_full'); ld(m, SKIP, 0); a.add_imm(1, 0); st(m, 0, SKIP)
    a.deflabel('ms_mx'); a.ldsl_pr(); a.rts(); a.nop()
    m.pool_jump()
    sys_subs(m)
    note_subs(m)
    seq_subs(m)
    trk_subs(m)
    prm_subs(m)
    usb_subs(m)
    ukey_subs(m)
    fast_subs(m)
    a.deflabel('ms_end')
pg.on_inactive(inactive_and_subs)

def ref_peaks(L):
    n = len(L); out = []
    for c in range(NCOL):
        a = (c * n) >> 8; b = ((c + 1) * n) >> 8; cnt = b - a; stp = max(cnt >> 5, 1); k = min(cnt, RPC)
        p = max((abs(L[a + i * stp]) for i in range(k)), default=0)
        out.append(min(p >> 8, 127))
    return out

if __name__ == '__main__':
    import math
    out = os.path.join(os.path.dirname(__file__), '..', 'MIDISCR.WAV'); pg.build_wav(out)
    from validate import Harness
    h = Harness(os.path.join(os.path.dirname(__file__), '..', 'mpc500_loader.bin')); h.fill_scratch(); e = h.emu
    h.ram_w32(TXWR, TXQ); h.ram_w32(TXRD, TXQ)
    FPF = 128                                             # frame per fire (~344 fire/s come sull'HW)
    got = []                                              # byte ricevuti (come il cavo: la coda si svuota a 3125 B/s)
    ALL = []                                              # tutti i pacchetti (O5_FIXTURE=file.json: li salva per i test JS)
    budget = [0.0]
    def drain(nbytes=None):
        rd = h.ram_r32(TXRD); wr = h.ram_r32(TXWR); k = 0
        while rd != wr and (nbytes is None or k < nbytes):
            got.append(e.rd(rd, 1)); rd = TXQ if rd == TXQ_END else rd + 1; k += 1
        h.ram_w32(TXRD, rd)
    def fire_t(n=1):
        for _ in range(n):
            h.ram_w32(FRAMES, (h.ram_r32(FRAMES) + FPF) & 0xFFFFFFFF); h.fire(1)
            budget[0] += FPF * 3125 / 44100; k = int(budget[0]); budget[0] -= k; drain(k)
    def pkts():
        """pacchetti completi ricevuti (quelli a meta' restano)"""
        res = []; i = 0
        while i < len(got):
            assert got[i] == 0xF0, got[i:i + 8]
            if 0xF7 not in got[i:]: break
            j = got.index(0xF7, i); res.append(got[i + 1:j]); i = j + 1
        del got[:i]; ALL.extend(res); return res
    h.ram_w32(FRAMES, 0xFFFFC000)                         # giro del contatore durante il test
    def v35(b): return sum(b[i] << (7 * i) for i in range(5))
    def mkblock(L, s, en, name=b'KICK'):
        blk = h.list_end(); n = len(L); size = (0x100 + 2 * n + 3) & ~3
        h.ram_w32(blk, size)
        for i, c in enumerate(name.ljust(16, b'\0')): h.ram_w8(blk + 4 + i, c)
        h.ram_w32(blk + 0x18, n); h.ram_w32(blk + 0x20, s); h.ram_w32(blk + 0x24, en); h.ram_w16(blk + 0x92, 1)
        for i, v in enumerate(L): h.ram_w16(blk + 0x100 + 2 * i, v & 0xffff)
        h.ram_w32(blk + size, 0); return blk
    n = 30000
    L = [int(30000 * math.exp(-i / 4000) * math.sin(i / 7)) for i in range(n)]
    blk = mkblock(L, 1000, 25000); h.ram_w32(MGR + 8, blk)
    for i, c in enumerate(b"TRIM st:  1000  end: 25000      "): h.ram_w8(LCD_SHADOW + i, c)
    h.load_hub(); h.load_wav(out); fire_t(400)              # ~1,2 s
    P = pkts()
    assert all(p[0] == 0x7D for p in P)
    T = [p for p in P if p[1] == 3]; W = [p for p in P if p[1] == 2]; D = [p for p in P if p[1] == 1]
    assert T and len(T[0]) == PKT_T - 2 and (v35(T[0][3:8]), v35(T[0][8:13]), v35(T[0][13:18])) == (n, 1000, 25000), T[0]
    sig = T[0][2]; assert all(p[2] == sig for p in T + W)
    wave = [None] * 256
    for p in W:
        assert len(p) == PKT_W - 2; ch = p[3]; wave[32 * ch:32 * ch + 32] = p[4:36]
    assert wave == ref_peaks(L), [i for i in range(256) if wave[i] != ref_peaks(L)[i]][:5]
    assert D and bytes(D[0][4:36]) == b"TRIM st:  1000  end: 25000      " and D[0][3] == 0
    print("  ok all'avvio: trim (len %d, start 1000, end 25000), forma d'onda 256 colonne = modello, display" % n)
    # trim mosso: arriva entro ~1 slot
    h.ram_w32(blk + 0x20, 4321); t0 = 0; T2 = []
    while not T2 and t0 < 60:
        fire_t(1); t0 += 1; T2 = [p for p in pkts() if p[1] == 3 and v35(p[8:13]) == 4321]
    assert T2 and T2[0][2] == sig, t0
    print("  ok start mosso -> pacchetto TRIM ricevuto dopo %d fire (%.0f ms)" % (t0, t0 * FPF * 1000 / 44100))
    # rotella continua sul trim + display che cambia: banda
    nb = 0; sk0 = h.ram_r32(SKIP)
    for k in range(344):
        h.ram_w32(blk + 0x24, 25000 - k * 10); h.ram_w8(LCD_SHADOW + 31, 0x30 + k % 10); fire_t(1)
        nb += sum(len(p) + 2 for p in pkts())
    assert nb <= 0.35 * 3125 and h.ram_r32(SKIP) == sk0, (nb, h.ram_r32(SKIP))
    print("  ok trim e display che cambiano di continuo: %d B in 1 s (%d%% della banda MIDI), niente saltato" % (nb, nb * 100 // 3125))
    # sample cambiato: nuovo sig, nuova forma d'onda
    L2 = [int(20000 * math.sin(i / 3)) if (i // 2000) % 2 else 0 for i in range(9000)]
    b2 = mkblock(L2, 0, 8999, b'SNARE'); h.ram_w32(MGR + 8, b2); fire_t(300)
    P = pkts(); W = [p for p in P if p[1] == 2]; T = [p for p in P if p[1] == 3]
    T = [p for p in T if p[2] == (sig + 1) & 0x7F]; assert T and v35(T[0][3:8]) == 9000
    wave = [None] * 256
    for p in W:
        if p[2] == T[0][2]: wave[32 * p[3]:32 * p[3] + 32] = p[4:36]
    assert wave == ref_peaks(L2)
    print("  ok cambio sample: nuovo numero, forma d'onda nuova = modello")
    # forma d'onda ripetuta ogni 3 s (per chi apre la pagina dopo)
    fire_t(int(WKEEP / FPF) + 60); W = [p for p in pkts() if p[1] == 2]; assert len(W) == 8, len(W)
    # coda piena (clock dell'OS): mai attese, niente scritto
    drain(); got.clear()
    h.ram_w32(TXRD, TXQ + 5); h.ram_w32(TXWR, TXQ + 5 - 10 + 128); before = bytes(e.rd(TXQ + i, 1) for i in range(128))
    sk = h.ram_r32(SKIP); h.ram_w32(b2 + 0x20, 77); h.ram_w32(FRAMES, h.ram_r32(FRAMES) + 4096); h.fire(1)
    assert h.ram_r32(TXWR) == TXQ + 5 - 10 + 128 and bytes(e.rd(TXQ + i, 1) for i in range(128)) == before and h.ram_r32(SKIP) == sk + 1
    h.ram_w32(TXRD, h.ram_r32(TXWR)); got.clear()
    # nessun sample
    h.ram_w32(MGR + 8, 0); fire_t(80); T = [p for p in pkts() if p[1] == 3]; assert T and v35(T[-1][3:8]) == 0
    # v5 tagli: cassetta in B+MBOX_OFF (B = MGR[1] del loader)
    h.ram_w32(MGR + 8, b2); fire_t(300); pkts()
    B = h.ram_r32(MGR + 4); MB = B + MBOX_OFF
    C = [p for p in pkts()]
    def mbox(n, pos, active=1, blk_=None, typ=1):
        h.ram_w32(MB, MBOX_MAGIC); h.ram_w32(MB + 8, typ); h.ram_w32(MB + 0xC, blk_ or b2); h.ram_w32(MB + 0x10, n)
        h.ram_w32(MB + 0x14, active)
        for i, v in enumerate(pos): h.ram_w32(MB + 0x20 + 4 * i, v)
        h.ram_w32(MB + 4, (h.ram_r32(MB + 4) + 1) & 0xFFFFFFFF)
    def chops(nf=120):
        fire_t(nf); res = {}
        for p in pkts():
            if p[1] != 4: continue
            sg, ms, part, n_, k = p[2:7]; assert len(p) == 7 + 4 * k, p
            res.setdefault(ms, {'n': n_, 'sig': sg})
            res[ms][part] = [sum(p[7 + 4 * i + j] << (7 * j) for j in range(4)) for i in range(k)]
        return res
    POS = [i * 300 + (i * i) % 17 for i in range(20)]
    mbox(20, POS); r = chops(); ms = h.ram_r32(MB + 4) & 0x7F
    assert ms in r and r[ms]['n'] == 20 and r[ms][0] + r[ms][1] == POS and r[ms]['sig'] == h.ram_r32(SIG), r
    POS2 = [5, 1000, 2000]; mbox(3, POS2); r = chops(); ms = h.ram_r32(MB + 4) & 0x7F
    assert r[ms]['n'] == 3 and r[ms][0] == POS2
    print("  ok tagli dalla cassetta: 20 posizioni in 2 pacchetti, poi aggiornati (3)")
    mbox(3, POS2, active=0); r = chops(); ms = h.ram_r32(MB + 4) & 0x7F; assert r[ms]['n'] == 0 and r[ms][0] == []
    mbox(3, POS2, blk_=blk); r = chops(); ms = h.ram_r32(MB + 4) & 0x7F; assert r[ms]['n'] == 0
    mbox(3, POS2); r = chops(); assert r[h.ram_r32(MB + 4) & 0x7F]['n'] == 3
    fire_t(int(WKEEP / FPF) + 60); assert any(p[1] == 4 for p in pkts()), "tagli non ripetuti"
    h.ram_w32(MB, 0); r = chops(); assert list(r.values())[-1]['n'] == 0
    print("  ok tool chiuso / altro sample / cassetta assente -> 0 tagli; ripetuti ogni 3 s")
    # v6 cursore del display
    h.ram_w16(LCD_CUR, 21); fire_t(40); D = [p for p in pkts() if p[1] == 1]; assert D and D[-1][3] == 21, D[-1][:5] if D else D
    h.ram_w16(LCD_CUR, 0); fire_t(40); D = [p for p in pkts() if p[1] == 1]; assert D and D[-1][3] == 0
    print("  ok cursore del display: posizione 21 -> pacchetto, spento -> 0")
    # v6 ascolto: parte subito (prima del turno)
    mbox(3, POS2); fire_t(60); pkts(); MP = MB + MBOX_PLAY
    def play(on, k, s_, e_):
        h.ram_w32(MP, on); h.ram_w32(MP + 4, k & 0xFFFFFFFF); h.ram_w32(MP + 8, s_); h.ram_w32(MP + 12, e_); h.ram_w32(MP + 16, h.ram_r32(MP + 16) + 1)
    play(1, 1, 1000, 1999); t = 0; P5 = []
    while not P5 and t < 10: fire_t(1); t += 1; P5 = [p for p in pkts() if p[1] == 5]
    p5 = P5[0]; assert len(p5) == PKT_P - 2 and p5[4:6] == [1, 2] and (v35(p5[6:11]), v35(p5[11:16])) == (1000, 1999), p5
    print("  ok ascolto fetta 2 (1000..1999): pacchetto PLAY ricevuto dopo %d fire (%.0f ms)" % (t, t * FPF * 1000 / 44100))
    play(0, 1, 1000, 1999); fire_t(10); P5 = [p for p in pkts() if p[1] == 5]; assert P5 and P5[0][4] == 0
    play(1, -1, 0, 8999); fire_t(10); P5 = [p for p in pkts() if p[1] == 5]; assert P5 and P5[0][5] == 0
    print("  ok rilascio -> spento; sample intero -> fetta 0")
    # v7 TELECOMANDO (MIDI IN): coda RX dell'OS, risposte nella coda TX
    from shasm import SHAsm
    EVLOG = 0x88E40000; h.ram_w32(EVLOG, 0)
    sa = SHAsm(OS_POST_EVENT)                                     # finto post_event: registra {type|code, data}
    sa.movl_pool(EVLOG, 1); sa.movl_ld(1, 0); sa.add_imm(1, 0); sa.movl_st(0, 1); sa.shll2(0); sa.shll(0); sa.add_rr(0, 1)
    sa.movl_ld(5, 0); sa.movl_st(0, 1); sa.movl_ld_disp(5, 4, 0); sa.movl_st_disp(0, 4, 1); sa.rts(); sa.nop()
    blob = sa.assemble()
    for i in range(0, len(blob), 2): e.wr(OS_POST_EVENT + i, struct.unpack('<H', blob[i:i+2])[0], 2)
    def rx(bs):
        w = h.ram_r32(RXWR)
        for b_ in bs: h.ram_w8(w, b_); w = RXQ if w == RXQ_END else w + 1
        h.ram_w32(RXWR, w)
    def v(x, n): return [(x >> (7 * i)) & 0x7F for i in range(n)]
    def ask(bs, typ, nf=20):
        rx(bs); fire_t(nf); R = [p for p in pkts() if p[1] == typ]; assert R, (typ, bs[:6]); return R[-1]
    h.ram_w32(RXWR, RXQ + 100); h.ram_w32(MYRD, 0); fire_t(2)    # prima lettura: parte da dove scrive l'OS (vicino al giro)
    r = ask([0xF0, 0x7D, 0x10, 5, 0xF7], 0x11); assert r[2:4] == [5, VER], r
    for i, c in enumerate(b"HELLO PEEK TEST!"): h.ram_w8(LCD_SHADOW + i, c)
    r = ask([0xF0, 0x7D, 0x12, 6] + v(LCD_SHADOW, 5) + [16, 0xF7], 0x13)
    assert r[2:4] == [6, 16] and bytes((r[4 + 2 * i] << 4) | r[5 + 2 * i] for i in range(16)) == b"HELLO PEEK TEST!", r
    data = [0xDE, 0xAD, 0x00, 0x7F, 0x80]
    r = ask([0xF0, 0x7D, 0x14, 7] + v(0x88E30000, 5) + [5] + sum(([x >> 4, x & 15] for x in data), []) + [0xF7], 0x15)
    assert r[2] == 7 and [e.rd(0x88E30000 + i, 1) for i in range(5)] == data
    print("  ok telecomando: PING (ver %d), PEEK 16 byte, POKE 5 byte" % VER)
    # ---- v18 (duncehat) tests: PEEK7 + HASH ----
    def ck(bs):
        x = 0
        for b_ in bs: x ^= b_
        return x & 0x7F
    def unpk7(b, n):
        out, i = [], 0
        while len(out) < n:
            hi = b[i]; i += 1
            for j in range(7):
                if len(out) == n: break
                out.append(b[i] | (((hi >> j) & 1) << 7)); i += 1
        return out, i
    def pk7_req(idn, addr, n, bad_chk=False, extra=False):
        body = [0x28, idn] + v(addr, 5) + [n] + ([0] if extra else [])
        return [0xF0, 0x7D] + body + [ck(body) ^ (1 if bad_chk else 0), 0xF7]
    def fnv(addr, ln):
        h = 0x811C9DC5
        for i in range(0, ln, 4):
            w = e.rd(addr + i, 1) | e.rd(addr + i + 1, 1) << 8 | e.rd(addr + i + 2, 1) << 16 | e.rd(addr + i + 3, 1) << 24
            h = ((h ^ w) * 0x01000193) & 0xFFFFFFFF
        return h
    def hash_req(idn, addr, ln, bad_chk=False):
        body = [0x2A, idn] + v(addr, 5) + v(ln, 2)
        return [0xF0, 0x7D] + body + [ck(body) ^ (1 if bad_chk else 0), 0xF7]
    P7 = 0x88E32000; pat = [(i * 151 + 7) & 0xFF for i in range(4096)]
    for i, b_ in enumerate(pat): h.ram_w8(P7 + i, b_)
    for k, n_ in enumerate((1, 6, 7, 8, 14, 32, 62, 63)):
        r = ask(pk7_req(50 + k, P7 + 3 * k, n_), 0x29)
        assert r[2] == 50 + k and r[3] == n_ and ck(r[1:-1]) == r[-1], r
        data, used = unpk7(r[4:-1], n_)
        assert used == len(r) - 5 and data == pat[3 * k:3 * k + n_], (n_, data[:8])
        assert all(x < 0x80 for x in r), r
    assert len(r) + 2 == 79, len(r)                                             # 63 bytes: 79 on the wire
    for k, (n_, kw) in enumerate(((0, {}), (64, {}), (100, {}), (10, dict(bad_chk=True)), (10, dict(extra=True)))):
        r = ask(pk7_req(60 + k, P7, n_, **kw), 0x29); assert r[2:4] == [60 + k, 0x7F] and len(r) == 5, (n_, kw, r)
    print("  ok v18 PEEK7: 1..63 bytes packed7 + chk (63 B = 79 B on the wire, was 32 B = 70 B); refused: n 0 / > 63, chk, length")
    for k, (ad, ln) in enumerate(((P7, 4096), (P7 + 4, 16), (P7 + 100, 1000), (0x881DB59C, 2048))):
        r = ask(hash_req(70 + k, ad, ln), 0x2B, nf=30)
        assert r[2:4] == [70 + k, 0] and ck(r[1:-1]) == r[-1], r
        assert v35(r[4:9]) == fnv(ad, ln), (hex(v35(r[4:9])), hex(fnv(ad, ln)))
    h1 = v35(r[4:9]); old_ = e.rd(0x881DB59C + 1000, 1); h.ram_w8(0x881DB59C + 1000, old_ ^ 1)
    r = ask(hash_req(75, 0x881DB59C, 2048), 0x2B); assert v35(r[4:9]) != h1; h.ram_w8(0x881DB59C + 1000, old_)
    for k, (ad, ln, kw) in enumerate(((P7, 0, {}), (P7, 4100, {}), (P7, 6, {}), (P7 + 2, 16, {}), (P7, 16, dict(bad_chk=True)),
                                     (0x87FFFFF0, 32, {}), (0x8FFFFFF0, 32, {}), (0xA4000000, 4, {}))):
        r = ask(hash_req(80 + k, ad, ln, **kw), 0x2B); assert r[2:4] == [80 + k, ST_BAD] and v35(r[4:9]) == 0, (hex(ad), ln, kw, r)
    print("  ok v18 HASH: FNV-1a of 4..4096 bytes = the Python reference, one changed bit changes it; refused 3: len 0 / > 4096 /"
          "\n     not x4, addr not x4, chk, outside SDRAM 0x88000000..0x8FFFFFFF (nothing read)")
    r = ask([0xF0, 0xF8, 0x7D, 0x16, 8] + v(2, 2) + v(0x1D, 2) + v(0, 5) + [0xF8, 0xF7], 0x17)    # PLAY premuto (clock in mezzo)
    rx([0x90, 0x24, 0x40]); r = ask([0xF0, 0x7D, 0x16, 9] + v(6, 2) + v(0, 2) + v((-3) & 0xFFFFFFFF, 5) + [0xF7], 0x17)  # rotella -3
    n_ = h.ram_r32(EVLOG); ev = [(h.ram_r32(EVLOG + 8 * k + 8), h.ram_r32(EVLOG + 8 * k + 12)) for k in range(n_)]
    assert ev == [(2 | (0x1D << 16), 0), (6, 0xFFFFFFFD)], [(hex(x), hex(y)) for x, y in ev]
    rx([0xF0, 0x7D, 0x10, 1, 0x90, 0xF7]); fire_t(20); assert not [p for p in pkts() if p[1] == 0x11]   # SysEx interrotto: ignorato
    print("  ok EVENT -> post_event dell'OS (tasto PLAY, rotella -3), clock F8 dentro il SysEx ignorato, SysEx interrotto scartato")
    # v8 VISTE: cassetta B+VBOX_OFF, pacchetti 0x30 (packed7 + chk), CAPS
    from mpcmod import VSLOT
    VB = h.ram_r32(MGR + 4) + VBOX_OFF; h.ram_w32(VB, VBOX_MAGIC)
    def unpack7(b):
        out = []
        for i in range(0, len(b), 8):
            hi = b[i]; out += [(x | (0x80 if hi >> j & 1 else 0)) for j, x in enumerate(b[i + 1:i + 8])]
        return bytes(out)
    def vslot(n): return VB + n * VSLOT
    def vput(n, payload, ver=1):
        S_ = vslot(n); h.ram_w32(S_ + V_LEN, len(payload)); h.ram_w32(S_ + V_VER, ver)
        for i, c in enumerate(payload): h.ram_w8(S_ + V_PAY + i, c)
        h.ram_w32(S_ + V_SEQ, (h.ram_r32(S_ + V_SEQ) + 1) & 0xFFFFFFFF)
    alive = set()
    def fire_v(nf):                                        # come un add-on vivo: battito a ogni fire
        res = []
        for _ in range(nf):
            for n_ in alive: h.ram_w32(vslot(n_) + V_ALIVE, h.ram_r32(FRAMES))
            fire_t(1); res += pkts()
        return res
    def views(P):
        got_ = {}
        for p in P:
            if p[1] != 0x30: continue
            assert p[-1] == (eval('^'.join(map(str, p[1:-1]))) & 0x7F), "chk"
            vw, ver, sq, part, npt = p[2:7]
            d = got_.setdefault((vw, sq), {'ver': ver, 'n': npt, 'parts': {}}); d['parts'][part] = unpack7(p[7:-1])
        full = {}
        for (vw, sq), d in got_.items():
            if len(d['parts']) == d['n']: full[(vw, sq)] = (d['ver'], b''.join(d['parts'][i] for i in range(d['n'])))
        return full
    pay = bytes([1]) + bytes((i * 37) & 0xFF for i in range(48))        # vista MUTE di prova (byte > 0x7F inclusi)
    alive.add(4); vput(4, pay); s4 = h.ram_r32(vslot(4) + V_SEQ) & 0x7F
    P = fire_v(200); V = views(P); assert V.get((4, s4)) == (1, pay), V.keys()
    nv = sum(len(p) + 2 for p in P if p[1] == 0x30)
    print("  ok vista MUTE (49 byte, 2 parti packed7 + chk) ricomposta uguale; %d B" % nv)
    big = bytes((i * 101 + 7) & 0xFF for i in range(300)); alive.add(9); vput(9, big, ver=3); s9 = h.ram_r32(vslot(9) + V_SEQ) & 0x7F
    pay2 = bytes([2]) + bytes(48); vput(4, pay2); s4b = h.ram_r32(vslot(4) + V_SEQ) & 0x7F
    P = fire_v(300); V = views(P)
    assert V.get((9, s9)) == (3, big) and V.get((4, s4b)) == (1, pay2), list(V.keys())
    nb = sum(len(p) + 2 for p in P); assert nb <= 0.35 * 3125 * 300 * FPF / 44100, nb
    print("  ok vista da 300 byte (8 parti) + cambio della vista MUTE: entrambe complete, banda %d%%" % (nb * 100 * 44100 // (3125 * 300 * FPF)))
    P = fire_v(int(VKEEP / FPF) + 40); assert any(p[1] == 0x30 and p[2] == 4 for p in P), "vista non ripetuta"
    alive.discard(9); fire_v(int(VALIVE / FPF) + 10); P = fire_v(int(VKEEP / FPF) + 40)
    assert not any(p[1] == 0x30 and p[2] == 9 for p in P) and any(p[1] == 0x30 and p[2] == 4 for p in P)
    print("  ok viste ripetute ogni 2 s; vista senza battito (add-on cancellato) non piu' mandata")
    # seq che cambia a meta' invio: il ricevitore non vede mai un miscuglio
    alive.add(9); vput(9, big); fire_v(3); big2 = bytes(300); vput(9, big2); s9b = h.ram_r32(vslot(9) + V_SEQ) & 0x7F
    P = fire_v(300); V = views(P)
    assert V.get((9, s9b)) == (1, big2) and all(v[1] in (big, big2) for k, v in V.items() if k[0] == 9)
    print("  ok vista cambiata durante l'invio: si riparte, mai parti mescolate")
    for n_ in alive: h.ram_w32(vslot(n_) + V_ALIVE, h.ram_r32(FRAMES))
    r = ask([0xF0, 0x7D, 0x18, 11, 0, 0xF7], 0x19)
    pairs = [tuple(r[5 + 2 * i:7 + 2 * i]) for i in range(r[4])]
    assert r[2:4] == [11, 1] and (4, 1) in pairs and (9, 1) in pairs and {p_[0] for p_ in pairs} <= {4, 9, 7, 10, 11}, r
    assert r[-1] == (eval('^'.join(map(str, r[1:-1]))) & 0x7F), r
    print("  ok CAPS: proto 1, viste vive %s, chk" % pairs)
    # v11 VISTE DI SISTEMA (con un'app collegata: CAPS negli ultimi 10 s) e AZIONE livello
    PROG_ = 3; pbase = PROG_BASE + PROG_ * PROG_STRIDE + PAD_OFF; h.ram_w16(PROG_IDX, PROG_); h.ram_w8(BANKOBJ, 2)
    NM = []
    for p_ in range(48):
        nm = (b'PAD%02d LONGNAME' % p_) if p_ % 5 else b''
        for i, c in enumerate(nm.ljust(16, b'\0')): h.ram_w8(pbase + p_ * PAD_SIZE + i, c)
        l1 = b'' if nm else b'L1 %02d' % p_
        for i, c in enumerate(l1.ljust(16, b'\0')): h.ram_w8(pbase + p_ * PAD_SIZE + 0x18 + i, c)
        h.ram_w8(pbase + p_ * PAD_SIZE + LEVEL, (p_ * 2) % 101); NM.append((nm or l1)[:16].ljust(16, b'\0'))
    ask([0xF0, 0x7D, 0x18, 12, 0, 0xF7], 0x19)
    V = views(fire_v(1500)); last = lambda n_: [v_ for k_, v_ in sorted(V.items()) if k_[0] == n_]
    assert last(10) and last(10)[-1][1] == bytes([PROG_, 0, 2] + [(p_ * 2) % 101 for p_ in range(48)]), last(10)
    assert last(7) and last(7)[-1][1] == bytes([PROG_, 0]) + b''.join(NM), last(7)[-1][1][:40] if last(7) else None
    mm = last(11)[-1][1]; used, tot, ns, fr = struct.unpack('<IIHI', mm[:14])
    assert len(mm) == MEM_LEN and 0 < used < tot and ns >= 3, (used, tot, ns)
    print("  ok viste di sistema: MIX (program, banco, 48 livelli), PADS (48 nomi da 16, layer 1 se vuoto), MEM (%d sample, %d KB usati)" % (ns, used // 1024))
    def act(id_, vista, azione, arg):
        msg = [0xF0, 0x7D, 0x40, id_, vista, azione] + v(arg, 5); x = 0
        for b_ in msg[2:]: x ^= b_
        return ask(msg + [x & 0x7F, 0xF7], 0x41)
    lvl = lambda p_: e.rd(pbase + p_ * PAD_SIZE + LEVEL, 1)
    r = act(13, 10, 0x10, 77 | (5 << 7) | (PROG_ << 13)); assert r[2:4] == [13, 0] and lvl(5) == 77, (r, lvl(5))
    r = act(14, 10, 0x10, 50 | (5 << 7) | (4 << 13)); assert r[2:4] == [14, 3] and lvl(5) == 77, "program cambiato: rifiutata"
    r = act(15, 10, 0x10, 101 | (6 << 7) | (PROG_ << 13)); assert r[2:4] == [15, 3] and lvl(6) == 12, "livello > 100"
    r = act(16, 10, 0x10, 50 | (48 << 7) | (PROG_ << 13)); assert r[2:4] == [16, 3], "pad 48"
    r = act(17, 5, 0x10, 0); assert r[2:4] == [17, 1], "vista che MIDI Screen non conosce"
    assert r[-1] == (eval('^'.join(map(str, r[1:-1]))) & 0x7F)
    V = views(fire_v(600)); assert last(10) and last(10)[-1][1][3 + 5] == 77, "la vista MIX segue il livello nuovo"
    print("  ok azione 'livello' (vista 10): eseguita solo col program giusto, pad < 48, livello <= 100; esiti 0/3/1")
    # OFF
    h.ram_w32(EVQ + 0x68, pg.page); h.ram_w8(ONS, 0); fire_t(40); pkts(); fire_t(400); assert pkts() == []   # (40: l'ultimo pacchetto gia' in coda DIN finisce di uscire)
    print("  ok forma d'onda ripetuta ogni 3 s; coda piena = salta; nessun sample; OFF = silenzio")
    # ---- v12 (duncehat) tests: TX copy in pieces ----
    # SR is tracked here (shemu ignores 'ldc rn,sr'; 'stc sr' returns e.srv). blocked = SR.IMASK 15.
    srun = [0, 0]; hook = [None]; step0 = e.step
    def step_sr():
        w_ = e.rd(e.pc, 2); was = (getattr(e, 'srv', 0) >> 4) & 15 == 15
        step0()
        if w_ & 0xF0FF == 0x400E:
            e.srv = e.r[(w_ >> 8) & 15]
            if was and (e.srv >> 4) & 15 != 15 and hook[0]: hook[0]()       # just unblocked: an interrupt may run now
        if (getattr(e, 'srv', 0) >> 4) & 15 == 15: srun[0] += 1; srun[1] = max(srun[1], srun[0])
        else: srun[0] = 0
    e.step = step_sr
    MASK_MAX = 200                        # v11: 575 for a PEEK 32 reply (crackle on HW), <= 463 otherwise (clean)
    src = 0x88E31000; want = [(i * 37 + 5) & 0xFF for i in range(32)]
    for i, b_ in enumerate(want): h.ram_w8(src + i, b_)
    def load(seconds, check):
        """app-style load: next PEEK 32 as soon as the reply is in; returns (replies, display packets, F8 seen)"""
        nrep = ndisp = nf8 = fr = 0; idn = 30; cur = []; inside = False
        while fr < int(seconds * 344):
            idn = idn % 120 + 1
            rx([0xF0, 0x7D, 0x12, idn] + v(src, 5) + [32, 0xF7]); ok = False
            for _ in range(80):
                fire_t(1); fr += 1
                if fr % 100 == 0:
                    for i, c in enumerate(("LOAD %5d" % fr).ljust(32).encode()): h.ram_w8(LCD_SHADOW + i, c)
                for b_ in got:                                       # our own parser: F8 must never be inside a packet
                    if b_ == 0xF8: assert not inside, "F8 inside a packet"; nf8 += 1; continue
                    if b_ == 0xF0: inside = True; cur = []; continue
                    if b_ == 0xF7:
                        inside = False
                        if cur[:1] == [0x7D] and cur[1] == 1: ndisp += 1
                        if cur[:3] == [0x7D, 0x13, idn]:
                            assert cur[3] == 32 and [(cur[4 + 2 * i] << 4) | cur[5 + 2 * i] for i in range(32)] == want, cur
                            ok = True
                        continue
                    assert inside, "byte outside a packet: %02X" % b_; cur.append(b_)
                del got[:]
                if ok: nrep += 1; break
            assert ok, "no reply to PEEK id %d" % idn
            check()
        return nrep, ndisp, nf8
    rx([0xF0, 0x7D, 0x18, 40, 0, 0xF7]); fire_t(20); pkts()                 # CAPS: app connected (system views on)
    h.ram_w8(ONS, 1); srun[1] = 0
    nrep, ndisp, _ = load(2, lambda: None)
    assert ndisp >= 4, ndisp
    assert srun[1] <= MASK_MAX, srun[1]
    print("  ok v12 carico a raffica (app collegata): %d PEEK da 32 giuste, %d display; interrupt bloccati al massimo %d istruzioni"
          % (nrep, ndisp, srun[1]))
    # race: the OS puts a MIDI clock byte (F8) into the queue from an interrupt, right after we unblock interrupts.
    #   Every other fire, at the k-th unblock of that fire (k = 1..6 in turn: after the room check, between pieces, after
    #   the end), so every spot of a copy gets hit. (Real HW: a clock byte every ~15 ms, a copy takes microseconds.)
    cnt = [0, 0, -1, 0, 0]                # unblocks this fire, F8 put, FRAMES of this fire, fire count, k
    def os_clock():
        f_ = h.ram_r32(FRAMES)
        if f_ != cnt[2]: cnt[2] = f_; cnt[0] = 0; cnt[3] += 1
        cnt[0] += 1
        if cnt[3] % 2 or cnt[0] != (cnt[3] // 2) % 6 + 1: return
        wr_ = h.ram_r32(TXWR); rd_ = h.ram_r32(TXRD)
        if ((rd_ - wr_ - 1) & 0x7F) == 0: return                          # queue full: the OS would wait
        h.ram_w8(wr_, 0xF8); h.ram_w32(TXWR, TXQ if wr_ == TXQ_END else wr_ + 1); cnt[1] += 1
    hook[0] = os_clock; sk0 = h.ram_r32(SKIP)
    nrep, ndisp, nf8 = load(2, lambda: None)
    hook[0] = None; fire_t(100)
    for b_ in got: nf8 += b_ == 0xF8
    del got[:]
    assert nf8 == cnt[1] and cnt[1] > 50, (nf8, cnt)
    print("  ok v12 gara con l'OS: %d byte F8 dell'OS fra i pezzi, tutti fuori dai pacchetti; %d PEEK giuste (ripetute intere)"
          % (cnt[1], nrep))
    # v18: the same app-style load with PEEK7 63: data bytes per emulated second vs PEEK 32, interrupts still short
    def load7(seconds):
        nrep = fr = 0; idn = 30
        want7 = [e.rd(P7 + i, 1) for i in range(63)]
        while fr < int(seconds * 344):
            idn = idn % 120 + 1; rx(pk7_req(idn, P7, 63)); ok = False
            for _ in range(80):
                fire_t(1); fr += 1
                for p_ in pkts():
                    if p_[:3] == [0x7D, 0x29, idn]:
                        assert unpk7(p_[4:-1], 63)[0] == want7; ok = True
                if ok: nrep += 1; break
            assert ok, "no reply to PEEK7 id %d" % idn
        return nrep
    def load7x2(seconds):
        """the app's v18 way: two PEEK7 in flight (the next goes out while the MPC still sends the last reply)"""
        nrep = fr = 0; idn = 30; out = []
        want7 = [e.rd(P7 + i, 1) for i in range(63)]
        while fr < int(seconds * 344):
            while len(out) < 2:
                idn = idn % 120 + 1; rx(pk7_req(idn, P7, 63)); out.append(idn)
            fire_t(1); fr += 1
            for p_ in pkts():
                if p_[:2] == [0x7D, 0x29]:
                    assert p_[2] == out[0], (p_[2], out)                 # in order, none lost
                    assert unpk7(p_[4:-1], 63)[0] == want7; out.pop(0); nrep += 1
        return nrep
    srun[1] = 0; n32, _, _ = load(2, lambda: None); m32 = srun[1]
    srun[1] = 0; n63 = load7(2); m63 = srun[1]
    srun[1] = 0; n2 = load7x2(2); m2 = srun[1]; fire_t(60); pkts()
    assert max(m63, m2) <= MASK_MAX, (m63, m2)
    assert n63 * 63 > 1.6 * n32 * 32 and n2 > n63, (n63, n32, n2)
    print("  ok v18 carico PEEK7 63: %d B/s (PEEK 32: %d B/s, x%.2f); due in volo: %d B/s (x%.2f), in ordine, nessuna persa;"
          "\n     interrupt bloccati al massimo %d istruzioni"
          % (n63 * 63 // 2, n32 * 32 // 2, n63 * 63 / (n32 * 32), n2 * 63 // 2, n2 * 63 / (n32 * 32), max(m63, m2)))
    # ---- v19 (duncehat) tests: SEQ_DUMP ----
    import random
    rnd = random.Random(19)
    DSEQ = 0x88E40000
    def beat_events(bars=16):
        """a busy beat like Rufus' sequences: 6 drum tracks (kick, snare, hats every 16th, perc, chords of 2-3 pads at
        one tick), 12 LEVELS tune bytes on one track, an OCTNOTES octave byte now and then, then the end marker"""
        ev = []
        for b_ in range(bars):
            t0 = b_ * 384
            for k in range(16):
                ev.append((t0 + 24 * k, 3, 42, 60 + rnd.randrange(60), 12, 0, 0))             # hats
            for k in (0, 6, 10):
                ev.append((t0 + 24 * k, 1, 36, 127, 40, 0, 0))                               # kick
            for k in (4, 12):
                ev.append((t0 + 24 * k, 2, 38, 100 + rnd.randrange(27), 30, 0, 0))           # snare
                ev.append((t0 + 24 * k, 5, 39, 90, 30, 0, 0))                                # clap on top
            for k in range(0, 16, 3):
                ev.append((t0 + 24 * k + rnd.randrange(8), 4, 47 + k % 5, 70 + rnd.randrange(50), 18, 0, 0))
            for k in range(4):
                ev.append((t0 + 96 * k, 6, 60, 110, 90, (k * 20) & 0xFF, k % 2))           # tuned + octave
        ev.sort(key=lambda e_: e_[0])
        raw = b''.join(struct.pack('<IBBBBHBB4s', t, tr, 0x90, nt, vl, ln, 0, lv, bytes([oc, 0, 0, 0]))
                       for t, tr, nt, vl, ln, lv, oc in ev)
        return raw + struct.pack('<I12x', 0x7FFFFFFF)
    def mem(a_, n_): return bytes(e.rd(a_ + k, 1) for k in range(n_))
    def dump_req(idn, addr, count, first, bad_chk=False, extra=False):
        body = [0x2C, idn] + v(addr, 5) + v(count, 2) + [1 if first else 0] + ([0] if extra else [])
        return [0xF0, 0x7D] + body + [ck(body) ^ (1 if bad_chk else 0), 0xF7]
    def undump(stream, n_, prev):
        out, p_ = [], 0
        for _ in range(n_):
            mk = stream[p_] | stream[p_ + 1] << 8; p_ += 2; cur = bytearray(prev)
            for jj in range(16):
                if mk >> jj & 1: cur[jj] = stream[p_]; p_ += 1
            out.append(bytes(cur)); prev = cur
        assert p_ == len(stream), (p_, len(stream))
        return out
    EVS = beat_events()
    for k, b_ in enumerate(EVS): h.ram_w8(DSEQ + k, b_)
    NEV = len(EVS) // 16
    # one request at a time, the way the app continues after a short reply: whole list back byte for byte
    got_ev, at, idn, first, nreq, stream_bytes = [], 0, 90, True, 0, 0
    while at < NEV:
        idn = idn % 120 + 1
        r = ask(dump_req(idn, DSEQ + 16 * at, NEV - at, first), 0x2D, nf=30); nreq += 1
        assert r[2:4] == [idn, 0] and ck(r[1:-1]) == r[-1], r[:6]
        n_ = r[4]; stream = bytes(unpk7(r[5:-1], len(r[5:-1]) - (len(r[5:-1]) + 7) // 8)[0])
        assert len(r) + 2 <= 80 and len(stream) <= DUMP_RAW, (len(r), len(stream))
        ref_n, ref_s = dump_ref(mem, DSEQ + 16 * at, NEV - at, first)
        assert (n_, stream) == (ref_n, ref_s), (at, n_, ref_n)
        prev = bytes(16) if first else EVS[16 * at - 16:16 * at]
        got_ev += undump(stream, n_, prev); at += n_; first = False; stream_bytes += len(stream)
    assert b''.join(got_ev) == EVS
    print("  ok v19 SEQ_DUMP: %d events (%d notes) back byte for byte in %d replies = the Python reference; %.1f B per event"
          " (PEEK7: 16)" % (NEV, NEV - 1, nreq, stream_bytes / NEV))
    for k, (ad, cnt, fst, kw) in enumerate(((DSEQ, 0, True, {}), (DSEQ + 2, 4, True, {}), (DSEQ, 4, True, dict(bad_chk=True)),
                                           (DSEQ, 4, True, dict(extra=True)), (0x88000000, 4, False, {}),
                                           (0x8FFFFFF0, 4, True, {}), (0xA4000000, 1, True, {}))):
        r = ask(dump_req(100 + k, ad, cnt, fst, **kw), 0x2D)
        assert r[2:5] == [100 + k, ST_BAD, 0] and len(r) == 6, (hex(ad), cnt, fst, kw, r)
    print("  ok v19 SEQ_DUMP refused (3, nothing read): count 0, addr not x4, chk, length, the event before / the last"
          " one outside SDRAM, MMIO")
    # the app's way: two requests in flight, count guessed from the last replies, the rest asked again
    def dump_load(seconds):
        evs_done = fr = 0; idn = 30; out = {}; todo = [0]; avg = 7.0; nxt = 0
        while fr < int(seconds * 344):
            while len(out) < 2:
                if todo: at_ = todo.pop(0)
                else: at_ = nxt
                cnt = max(2, min(31, int(DUMP_RAW / avg)))
                cnt = min(cnt, NEV - at_) if at_ < NEV else cnt
                if at_ >= NEV: at_ = 0; nxt = 0                                 # (loop the list for the speed test)
                nxt = max(nxt, at_ + cnt)
                idn = idn % 120 + 1; rx(dump_req(idn, DSEQ + 16 * at_, cnt, at_ == 0)); out[idn] = (at_, cnt)
            fire_t(1); fr += 1
            for p_ in pkts():
                if p_[:2] == [0x7D, 0x2D]:
                    at_, cnt = out.pop(p_[2]); n_ = p_[4]
                    sb = len(p_[5:-1]) - (len(p_[5:-1]) + 7) // 8
                    if n_: avg = 0.7 * avg + 0.3 * (sb / n_)
                    if n_ < cnt: todo.append(at_ + n_)
                    evs_done += n_
        return evs_done
    srun[1] = 0; nd = dump_load(2); md = srun[1]; fire_t(60); pkts()
    assert md <= MASK_MAX, md
    pk7_notes = n2 * 63 / 16 / 2
    assert nd / 2 > 1.8 * pk7_notes, (nd / 2, pk7_notes)
    print("  ok v19 carico SEQ_DUMP (2 in volo): %d note/s (PEEK7 2 in volo: %d note/s, x%.2f; PEEK 32: %d note/s, x%.2f);"
          "\n     interrupt bloccati al massimo %d istruzioni" % (nd / 2, pk7_notes, nd / 2 / pk7_notes, n32 * 2 / 2,
                                                              nd / 2 / (n32 * 2 / 2), md))
    # ---- v13 (duncehat) tests: NOTE_ADD / NOTE_DEL / NOTE_MOVE on a fake arena (current sequence + one after it) ----
    from testseq import make_seq
    SEQA, SEQB = make_seq(), make_seq(bars=4, track=2)
    def arena_put(blocks):
        img = b''.join(blocks) + bytes(4); buf, off = e._region(ARENA_LO); buf[off:off + len(img)] = img
    def arena_ok(blocks):
        img = b''.join(blocks) + bytes(4); buf, off = e._region(ARENA_LO); return bytes(buf[off:off + len(img)]) == img
    def evs_of(blk): return [blk[EV_OFF + 16 * i:EV_OFF + 16 * i + 16] for i in range((len(blk) - EV_OFF) // 16 - 1)]
    def blk_with(blk, evs):
        b_ = bytearray(blk[:EV_OFF]) + b''.join(evs) + blk[-16:]; struct.pack_into('<I', b_, 0, len(b_)); return bytes(b_)
    def tick(x): return struct.unpack('<I', x[:4])[0]
    def evaddr(i): return ARENA_LO + EV_OFF + 16 * i
    def nib(bs): return sum(([x >> 4, x & 15] for x in bs), [])
    def nreq(cmd, rid, body, bad_chk=False):
        msg = [0x7D, cmd, rid] + body; x = 0
        for b_ in msg[1:]: x ^= b_
        return [0xF0] + msg + [(x ^ (1 if bad_chk else 0)) & 0x7F, 0xF7]
    def nask(cmd, rid, body, bad_chk=False):
        srun[1] = 0; r = ask(nreq(cmd, rid, body, bad_chk), cmd + 1, nf=12); x = 0
        for b_ in r[1:-1]: x ^= b_
        assert r[2] == rid and r[-1] == x & 0x7F and len(r) == 8, r
        return r[3], r[4] | r[5] << 7 | r[6] << 14, srun[1]
    def m_add(evs, ev_):
        j = 0
        while j < len(evs) and tick(evs[j]) <= tick(ev_): j += 1
        return evs[:j] + [ev_] + evs[j:], j
    def m_move(evs, i, t):
        rest = evs[:i] + evs[i + 1:]; j = 0
        while j < len(rest) and tick(rest[j]) <= t: j += 1
        rest.insert(j, struct.pack('<I', t) + evs[i][4:]); return rest, j
    def m_play(P, i, j):
        if j > i and evaddr(i) < P <= evaddr(j): return P - 16
        if j < i and evaddr(j) <= P <= evaddr(i): return P + 16
        return P
    SQ = v(ARENA_LO, 5)
    h.ram_w8(LED_MASK0, 0x02); h.ram_w8(LED_PLAY_ON, 0)                     # PLAY LED (9): mask[0] = 0x02, off
    arena_put([SEQA, SEQB]); h.ram_w32(CURSEQ, ARENA_LO); P0 = evaddr(10); h.ram_w32(PLAYPTR, P0)
    E0 = evs_of(SEQA); nb = len(SEQA) + len(SEQB)
    # ADD before the play pointer, DEL it again: back to the start, byte for byte
    new = struct.pack('<IBBBBH6x', 100, 1, 0x90, 60, 99, 24); E1, j = m_add(E0, new); assert j < 10, j
    st_, idx, irq_add = nask(NOTE_ADD, 50, SQ + nib(new))
    assert (st_, idx) == (0, j) and arena_ok([blk_with(SEQA, E1), SEQB]) and h.ram_r32(PLAYPTR) == P0 + 16, (st_, idx, j)
    st_, idx, irq_del = nask(NOTE_DEL, 51, SQ + v(j, 3) + nib(new))
    assert (st_, idx) == (0, j) and arena_ok([SEQA, SEQB]) and h.ram_r32(PLAYPTR) == P0, (st_, idx)
    # ADD after the play pointer (pointer stays), at the very end, and on a tick shared with other events (goes after them)
    for t_, rid in ((2000, 52), (3071, 53), (tick(E0[20]), 54)):
        E = evs_of(e._region(ARENA_LO)[0][e._region(ARENA_LO)[1]:][:struct.unpack('<I', bytes(e._region(ARENA_LO)[0][e._region(ARENA_LO)[1]:][:4]))[0]])
        new = struct.pack('<IBBBBH6x', t_, 1, 0x90, 61, 90, 12); E2, j = m_add(E, new); P = h.ram_r32(PLAYPTR)
        st_, idx, _ = nask(NOTE_ADD, rid, SQ + nib(new))
        assert (st_, idx) == (0, j) and arena_ok([blk_with(SEQA, E2), SEQB]), (t_, st_, idx, j)
        assert h.ram_r32(PLAYPTR) == (P + 16 if evaddr(j) <= P else P), t_
    print("  ok v13 NOTE_ADD / NOTE_DEL: event in the right place (equal ticks: after them), block size +-16, the next")
    print("     sequence moves along, play pointer follows; ADD then DEL = arena byte for byte as before")
    # MOVE: later, earlier, same place; the play pointer at several spots
    arena_put([SEQA, SEQB]); E = list(E0)
    same = next(i for i in range(1, len(E) - 1) if tick(E[i - 1]) < tick(E[i]) and tick(E[i]) + 1 < tick(E[i + 1]))
    seen = set()
    for i, t_, pi, rid in ((same, tick(E0[same]) + 1, same, 66), (3, 1000, 10, 60), (3, 1000, 2, 61), (40, 5, 20, 62),
                           (40, 5, 41, 63), (60, 3000, 60, 64), (100, 0, 0, 65), (0, 3071, 50, 67)):
        P = evaddr(pi); h.ram_w32(PLAYPTR, P); E2, j = m_move(E, i, t_)
        st_, idx, irq_mv = nask(NOTE_MOVE, rid, SQ + v(i, 3) + nib(E[i]) + v(t_, 5))
        assert (st_, idx) == (0, j) and arena_ok([blk_with(SEQA, E2), SEQB]), (i, t_, st_, idx, j)
        assert h.ram_r32(PLAYPTR) == m_play(P, i, j), (i, t_, hex(h.ram_r32(PLAYPTR)), hex(m_play(P, i, j)))
        seen.add((j > i) - (j < i)); E = E2
    assert seen == {-1, 0, 1}, seen
    print("  ok v13 NOTE_MOVE: later / earlier / same place, only the events in between move, next sequence untouched,")
    print("     play pointer follows (8 cases)")
    # refusals: nothing may change
    arena_put([SEQA, SEQB]); h.ram_w32(PLAYPTR, P0); n0 = len(E0); good = SQ + v(5, 3) + nib(E0[5])
    wrong = bytearray(E0[5]); wrong[7] ^= 1
    for name, cmd, body, want, extra in (
            ("other sequence", NOTE_DEL, v(ARENA_LO + 16, 5) + v(5, 3) + nib(E0[5]), ST_SEQ, None),
            ("event changed", NOTE_DEL, SQ + v(5, 3) + nib(wrong), ST_DIFF, None),
            ("event changed (move)", NOTE_MOVE, SQ + v(5, 3) + nib(wrong) + v(500, 5), ST_DIFF, None),
            ("bad chk", NOTE_DEL, good, ST_BAD, 'chk'),
            ("idx = count", NOTE_DEL, SQ + v(n0, 3) + nib(E0[5]), ST_BAD, None),
            ("short request", NOTE_ADD, SQ + nib(E0[5])[:-1], ST_BAD, None),
            ("tick = end", NOTE_ADD, SQ + nib(struct.pack('<I', 3072) + E0[5][4:]), ST_BAD, None),
            ("move to end", NOTE_MOVE, good + v(3072, 5), ST_BAD, None),
            ("playing (add)", NOTE_ADD, SQ + nib(E0[5]), ST_PLAY, 'play'),
            ("playing (del)", NOTE_DEL, good, ST_PLAY, 'play'),
            ("playing (move)", NOTE_MOVE, good + v(9, 5), ST_PLAY, 'play'),
            ("no sequence", NOTE_DEL, good, ST_SEQ, 'noseq'),
            ("arena full", NOTE_ADD, SQ + nib(E0[5]), ST_FULL, 'full')):
        if extra == 'play': h.ram_w8(LED_PLAY_ON, 0x02)
        if extra == 'noseq': h.ram_w32(CURSEQ, 0)
        if extra == 'full':                                            # make the next sequence reach the arena's top
            fb = ARENA_LO + len(SEQA); h.ram_w32(fb, ARENA_HI - 16 - fb); h.ram_w32(ARENA_HI - 16, 0)
        st_, _, _ = nask(cmd, 70, body, bad_chk=extra == 'chk')
        h.ram_w8(LED_PLAY_ON, 0); h.ram_w32(CURSEQ, ARENA_LO)
        if extra == 'full': h.ram_w32(ARENA_LO + len(SEQA), len(SEQB))
        assert st_ == want and arena_ok([SEQA, SEQB]) and h.ram_r32(PLAYPTR) == P0, (name, st_, want)
    print("  ok v13 refused without writing: other sequence 1, arena full 2, bad request 3 (chk, length, idx, tick at")
    print("     the end), event changed 4, PLAY LED on 5")
    # interrupts blocked: ADD/DEL move everything up to the end of the arena -> measure with 256 KB of sequences after it
    big = struct.pack('<I', 256 * 1024) + bytes(256 * 1024 - 4)
    arena_put([SEQA, SEQB, big]); new = struct.pack('<IBBBBH6x', 100, 1, 0x90, 60, 99, 24)
    st_, j, irq_big = nask(NOTE_ADD, 80, SQ + nib(new)); assert st_ == 0
    st_, _, irq_bigd = nask(NOTE_DEL, 81, SQ + v(j, 3) + nib(new)); assert st_ == 0 and arena_ok([SEQA, SEQB, big])
    kb = (len(SEQA) + len(SEQB) + len(big)) / 1024
    print("  ok v13 interrupts blocked (MPC stopped): ADD %d / DEL %d instr. with %d KB after it (~%d per KB);"
          % (irq_big, irq_bigd, kb, irq_big / kb))
    print("     small arena (%d KB): ADD %d, DEL %d, MOVE up to %d" % (nb // 1024, irq_add, irq_del, irq_mv))
    # ---- v14 (duncehat) tests: SEQ_OP new / copy / delete, running the REAL OS routines ----
    # The OS lives in RAM at 0x8849495C (= file offset + 0x8849495C after boot): copy the firmware there, keep every byte
    # a test or the harness already wrote (stubs, test data), stub only the page redraw (needs the live GUI objects;
    # checked on the MPC) and watch the "memory full" popup (must never be reached: MIDI Screen checks first).
    import validate as _val
    fw = open(os.environ.get('OPEN500_FIRMWARE', _val.FIRMWARE), 'rb').read(); OSRAM = 0x8849495C
    buf, off = e._region(OSRAM); old = bytes(buf[off:off + len(fw)])
    mrg = bytearray(fw)                                          # per 16-bit word: an instruction is never half kept
    for i in range(0, len(fw) - 1, 2):
        if old[i] or old[i + 1]: mrg[i:i + 2] = old[i:i + 2]
    buf[off:off + len(fw)] = mrg
    for i, w_ in enumerate((0x000B, 0x0009)): e.wr(OS_REDRAW + 2 * i, w_, 2)       # rts; nop
    seen_pc = set(); step1 = e.step
    jtrace = []
    def step_watch():
        if e.pc in (OS_POPUP, OS_REDRAW, OS_SQ_SELECT, OS_SQ_DEL, OS_SQ_COPY, OS_SQ_NEW, OS_TR_MUTE, OS_TR_SOLO): seen_pc.add(e.pc)
        if os.environ.get('O5_JTRACE'):
            w_ = e.rd(e.pc, 2)
            if w_ & 0xF0FF == 0x400B: jtrace.append((e.pc, e.r[(w_ >> 8) & 15], e.r[15])); del jtrace[:-40]
        try: step1()
        except Exception:
            for x in jtrace: print('   jsr at %08X -> %08X sp %08X' % x)
            raise
    e.step = step_watch
    LOCKC = SQ_BASE + 0x1A8390
    def sblk(num, bars=2, track=1, name=None):
        b_ = bytearray(make_seq(bars=bars, track=track)); b_[0x15] = num
        nm = (name or ("Seq%02d" % num)).encode(); b_[4:0x0F] = nm.ljust(11, b'\0'); return bytes(b_)
    TEMPL = bytearray(EV_OFF + 16); struct.pack_into('<I', TEMPL, 0, SQ_NEWSIZE); TEMPL[4:0x0F] = b"Sequence\0\0\0"
    struct.pack_into('<H', TEMPL, BARS_OFF, 2); struct.pack_into('<I', TEMPL, EV_OFF, EV_END)
    for i in range((EV_OFF - BART_OFF) // 4): struct.pack_into('<I', TEMPL, BART_OFF + 4 * i, (0x60 << 24) | (i * 384))
    def put_template(ok=True):
        t_ = bytearray(TEMPL)
        if not ok: struct.pack_into('<I', t_, 0, 0)
        buf_, o_ = e._region(SQ_TEMPLATE); buf_[o_:o_ + len(t_)] = t_
    def arena_blocks():
        """[(number, bytes)] walking the chain like the OS"""
        out = []; p_ = ARENA_LO
        while True:
            sz = h.ram_r32(p_)
            if sz == 0: return out
            assert 0x1C20 <= sz and p_ + sz < ARENA_HI, hex(sz)
            buf_, o_ = e._region(p_); out.append((buf_[o_ + 0x15], bytes(buf_[o_:o_ + sz]))); p_ += sz
    def addr_of(num):
        p_ = ARENA_LO
        while h.ram_r32(p_):
            if e.rd(p_ + 0x15, 1) == num: return p_
            p_ += h.ram_r32(p_)
        return SQ_DUMMY
    def setup(blocks, cur):
        arena_put([b_ for _, b_ in blocks]); h.ram_w32(SQ_STATE, 0); h.ram_w8(LED_PLAY_ON, 0); h.ram_w32(LOCKC, 0)
        put_template(); h.ram_w16(SQ_CURNUM, cur); h.ram_w32(CURSEQ, addr_of(cur)); h.ram_w32(PLAYPTR, addr_of(cur) + EV_OFF)
    def sreq(op, a_, b_, sel, bad_chk=False, extra=None):
        body = [0x7D, SEQ_OP, 90, op, a_, b_, sel]; x = 0
        for c in body[1:]: x ^= c
        msg = [0xF0] + body + [(x ^ (1 if bad_chk else 0)) & 0x7F] + ([5] if extra else []) + [0xF7]
        srun[1] = 0; seen_pc.clear(); r = ask(msg, SEQ_OP + 1, nf=12); x = 0
        for c in r[1:-1]: x ^= c
        assert r[2] == 90 and r[-1] == x & 0x7F and len(r) == 6, r
        assert OS_POPUP not in seen_pc, "the OS popup ran"
        assert h.ram_r32(LOCKC) == 0, "OS lock counter not back to 0"
        return r[3], r[4]
    def pointers_ok(cur):
        c_ = addr_of(cur)
        assert e.rd(SQ_CURNUM, 2) == cur and h.ram_r32(CURSEQ) == c_, (e.rd(SQ_CURNUM, 2), hex(h.ram_r32(CURSEQ)), hex(c_))
        if c_ != SQ_DUMMY: assert h.ram_r32(PLAYPTR) == c_ + EV_OFF, hex(h.ram_r32(PLAYPTR))
    TRK = [0xFD0 + 48 * t + k for t in range(49) for k in (0x22, 0x2B)]       # records 1..48 (+0)
    def same(x, y, selected=False):
        """byte for byte, except the 2 bytes per track record the OS's select sets in the SELECTED sequence"""
        if not selected: return x == y
        x, y = bytearray(x), bytearray(y)
        for k in TRK: x[k] = y[k] = 0
        return x == y
    H100, S3, S12, S7, H101 = sblk(100, 1), sblk(3, 2, 1, "Intro"), sblk(12, 4, 2, "Verse"), sblk(7, 1, 3, "Break"), sblk(101, 1)
    START = [(100, H100), (3, S3), (12, S12), (7, S7), (101, H101)]
    # NEW (current = 12, stays): a user-default block appended as number 20, nothing else moves, 100/101 kept
    setup(START, 12); st_, cur = sreq(OP_NEW, 20, 0, 12); B = arena_blocks()
    assert (st_, cur) == (0, 12) and [n for n, _ in B] == [100, 3, 12, 7, 101, 20], (st_, cur, [n for n, _ in B])
    assert all(same(B[i][1], START[i][1], B[i][0] == 12) for i in range(5)), "NEW changed another sequence"
    nb_ = B[5][1]; assert len(nb_) == SQ_NEWSIZE and struct.unpack_from('<I', nb_, EV_OFF)[0] == EV_END
    pointers_ok(12); assert OS_SQ_NEW in seen_pc and OS_REDRAW in seen_pc
    new_name = nb_[4:0x14]
    st_, _ = sreq(OP_NEW, 12, 0, 12); assert st_ == ST_USED and arena_blocks() == B, st_
    print("  ok v14 NEW 20: OS routine appends the user-default block (%d B, name %r), others byte for byte the same;"
          % (len(nb_), new_name.decode('latin-1')))
    print("     NEW on a used number refused (6)")
    # COPY 3 -> 30 (unused): 100/101 dropped like the MPC's DO IT, so 12 MOVES in memory: pointers must follow
    setup(START, 12); st_, cur = sreq(OP_COPY, 3, 30, 12); B = arena_blocks()
    assert (st_, cur) == (0, 12) and [n for n, _ in B] == [3, 12, 7, 30], [n for n, _ in B]
    assert B[0][1] == S3 and same(B[1][1], S12, True) and B[2][1] == S7
    cp = B[3][1]; assert len(cp) == len(S3) and cp[EV_OFF:] == S3[EV_OFF:] and cp[0x16:EV_OFF] == S3[0x16:EV_OFF], "copy differs"
    pointers_ok(12); irq_cp = srun[1]
    st_, _ = sreq(OP_COPY, 7, 3, 12); assert st_ == ST_USED and arena_blocks() == B
    st_, cur = sreq(OP_COPY_OVER, 7, 3, 12); B2 = arena_blocks()
    assert (st_, cur) == (0, 12) and [n for n, _ in B2] == [12, 7, 30, 3] and B2[3][1][EV_OFF:] == S7[EV_OFF:], [n for n, _ in B2]
    pointers_ok(12)
    print("  ok v14 COPY 3 -> 30: exact copy at the end, 100/101 dropped, sequence 12 moved and the OS pointers followed;")
    print("     onto a used number refused (6) unless 'overwrite' (0x12): then the OS deletes the old 3 first")
    # DELETE: one in the middle (current stays), then the current one (MPC is left on the empty number, like the MPC)
    setup(START, 7); st_, cur = sreq(OP_DEL, 3, 0, 7); B = arena_blocks()
    assert (st_, cur) == (0, 7) and [n for n, _ in B] == [12, 7] and B[0][1] == S12 and same(B[1][1], S7, True), [n for n, _ in B]
    pointers_ok(7); irq_del = srun[1]
    st_, cur = sreq(OP_DEL, 7, 0, 7); assert (st_, cur) == (0, 7) and [b_ for _, b_ in arena_blocks()] == [S12]
    pointers_ok(7); assert h.ram_r32(CURSEQ) == SQ_DUMMY
    print("  ok v14 DELETE: middle one gone, the rest slides down byte for byte, pointers follow; deleting the current")
    print("     sequence leaves the MPC on that (now empty) number")
    # refusals: nothing may change
    for name, args, want, how in (
            ("bad chk", (OP_DEL, 3, 0, 12), ST_BAD, 'chk'), ("long request", (OP_DEL, 3, 0, 12), ST_BAD, 'long'),
            ("number 0", (OP_DEL, 0, 0, 12), ST_BAD, None), ("number 100", (OP_DEL, 100, 0, 12), ST_BAD, None),
            ("sel 0", (OP_DEL, 3, 0, 0), ST_BAD, None), ("unknown op", (9, 3, 0, 12), ST_BAD, None),
            ("copy onto itself", (OP_COPY_OVER, 3, 3, 12), ST_BAD, None), ("copy to 100", (OP_COPY_OVER, 3, 100, 12), ST_BAD, None),
            ("delete unused", (OP_DEL, 40, 0, 12), ST_EMPTY, None), ("copy from unused", (OP_COPY, 40, 41, 12), ST_EMPTY, None),
            ("PLAY LED", (OP_DEL, 3, 0, 12), ST_PLAY, 'led'), ("OS playing", (OP_NEW, 20, 0, 12), ST_PLAY, 'p1'),
            ("OS recording", (OP_COPY, 3, 30, 12), ST_PLAY, 'p2'), ("template broken", (OP_NEW, 20, 0, 12), ST_BAD, 'tpl'),
            ("full (new)", (OP_NEW, 20, 0, 12), ST_FULL, 'full'), ("full (copy)", (OP_COPY, 3, 30, 12), ST_FULL, 'full')):
        blocks = list(START)
        if how == 'full':                                        # a big block that leaves < one sequence of room
            big = bytearray(ARENA_HI - ARENA_LO - sum(len(b_) for _, b_ in START) - 0x1000); struct.pack_into('<I', big, 0, len(big))
            big[0x15] = 50; blocks.append((50, bytes(big)))
        setup(blocks, 12); before = arena_blocks()
        if how == 'led': h.ram_w8(LED_PLAY_ON, 0x02)
        if how in ('p1', 'p2'): h.ram_w32(SQ_STATE, int(how[1]))
        if how == 'tpl': put_template(False)
        st_, cur = sreq(*args, bad_chk=how == 'chk', extra=how == 'long')
        assert st_ == want and cur == 12 and arena_blocks() == before, (name, st_, want)
        assert not (seen_pc & {OS_SQ_DEL, OS_SQ_COPY, OS_SQ_NEW, OS_SQ_SELECT}), (name, seen_pc)
        pointers_ok(12)
    print("  ok v14 refused without calling the OS: bad request 3 (chk, length, number 0/100, sel 0, op, copy onto itself,")
    print("     broken user-default image), empty 7, playing 5 (LED, OS play, OS record), memory full 2 (no OS popup)")
    print("  ok v14 interrupts never blocked by SEQ_OP itself: longest blocked stretch %d / %d instr. (copy / delete)"
          % (irq_cp, irq_del))
    # ---- v15 (duncehat) tests: TRACK_OP mute / solo / solo switch / redraw, running the REAL OS setters ----
    def treq(op, trk, val, bad_chk=False, extra=False):
        body = [0x7D, TRACK_OP, 91, op, trk, val]; x = 0
        for c in body[1:]: x ^= c
        msg = [0xF0] + body + [(x ^ (1 if bad_chk else 0)) & 0x7F] + ([5] if extra else []) + [0xF7]
        seen_pc.clear(); r = ask(msg, TRACK_OP + 1, nf=12); x = 0
        for c in r[1:-1]: x ^= c
        assert r[2] == 91 and r[-1] == x & 0x7F and len(r) == 7, r
        return r[3], r[4], r[5]
    setup(START, 12); h.ram_w16(SOLO_SWITCH, 0); sq = addr_of(12)
    flags = lambda t: e.rd(sq + REC_FLAGS + 48 * t, 1)
    for t in range(1, 49): h.ram_w8(sq + REC_FLAGS + 48 * t, flags(t) & 0x3F)   # start: nothing muted / soloed
    def others_same(before, keep):
        now = arena_blocks()
        for (n0, b0), (n1, b1) in zip(before, now):
            assert n0 == n1
            if n0 != 12: assert b0 == b1, "TRACK_OP changed sequence %d" % n0
            else:
                d = [i for i in range(len(b0)) if b0[i] != b1[i]]
                assert all(i in keep for i in d), [hex(i) for i in d]
    before = arena_blocks()
    st_, bits, sw = treq(TOP_MUTE, 3, 1)
    assert (st_, bits, sw) == (0, 2, 0) and flags(3) & 0x80 and e.rd(sq + 0x1F, 1) == 1, (st_, bits, sw)
    assert OS_TR_MUTE in seen_pc and OS_REDRAW in seen_pc
    st_, bits, _ = treq(TOP_MUTE, 3, 1); assert (st_, bits) == (0, 2) and e.rd(sq + 0x1F, 1) == 1   # already muted: no count
    treq(TOP_MUTE, 48, 1); assert e.rd(sq + 0x1F, 1) == 2 and flags(48) & 0x80
    st_, bits, _ = treq(TOP_SOLO, 5, 1)
    assert (st_, bits) == (0, 1) and flags(5) & 0x40 and e.rd(sq + 0x1E, 1) == 1 and OS_TR_SOLO in seen_pc, (st_, bits, hex(flags(5)), e.rd(sq + 0x1E, 1), [hex(x) for x in seen_pc])
    st_, bits, sw = treq(TOP_SWITCH, 0, 1); assert (st_, bits, sw) == (0, 0, 1) and e.rd(SOLO_SWITCH, 2) == 1
    keep = {0x1E, 0x1F} | {REC_FLAGS + 48 * t for t in (3, 5, 48)}
    others_same(before, keep)
    treq(TOP_MUTE, 3, 0); treq(TOP_MUTE, 48, 0); treq(TOP_SOLO, 5, 0); st_, _, sw = treq(TOP_SWITCH, 0, 0)
    assert sw == 0 and e.rd(sq + 0x1E, 1) == 0 and e.rd(sq + 0x1F, 1) == 0 and arena_blocks() == before
    st_, bits, sw = treq(TOP_REDRAW, 0, 0); assert st_ == 0 and seen_pc == {OS_REDRAW}, seen_pc
    h.ram_w32(SQ_STATE, 1); h.ram_w8(LED_PLAY_ON, 0x02)                     # playing: allowed (the page does it too)
    st_, bits, _ = treq(TOP_MUTE, 7, 1); assert (st_, bits) == (0, 2); treq(TOP_MUTE, 7, 0)
    h.ram_w32(SQ_STATE, 0); h.ram_w8(LED_PLAY_ON, 0)
    print("  ok v15 TRACK_OP: mute / solo via the OS setters (bit 7 / bit 6 + counters seq+0x1F / +0x1E, no double count),")
    print("     solo switch u16 0x881D3B78, redraw after every op, works while playing; nothing else in memory changed")
    for name, args, want, how in (
            ("chk", (TOP_MUTE, 3, 1), ST_BAD, 'chk'), ("length", (TOP_MUTE, 3, 1), ST_BAD, 'long'),
            ("track 0", (TOP_MUTE, 0, 1), ST_BAD, None), ("track 49", (TOP_SOLO, 49, 1), ST_BAD, None),
            ("val 2", (TOP_MUTE, 3, 2), ST_BAD, None), ("switch with track", (TOP_SWITCH, 3, 1), ST_BAD, None),
            ("redraw val", (TOP_REDRAW, 0, 1), ST_BAD, None), ("op 9", (9, 0, 0), ST_BAD, None),
            ("unused sequence", (TOP_MUTE, 3, 1), ST_EMPTY, 'dummy')):
        setup(START, 12); h.ram_w16(SOLO_SWITCH, 0); before = arena_blocks()
        if how == 'dummy': h.ram_w32(CURSEQ, SQ_DUMMY)
        st_, bits, sw = treq(*args, bad_chk=how == 'chk', extra=how == 'long')
        assert (st_, bits, sw) == (want, 0, 0) and arena_blocks() == before and e.rd(SOLO_SWITCH, 2) == 0, (name, st_)
        assert not (seen_pc & {OS_TR_MUTE, OS_TR_SOLO, OS_REDRAW}), (name, seen_pc)
    print("  ok v15 refused without calling the OS: bad request 3 (chk, length, track 0/49, val 2, op, extra track/val),")
    print("     no current sequence 7")
    # ---- v16 (duncehat) tests: USB_OP enter / exit / status, running the REAL OS Type-field handler 0x884D3E6E ----
    # Real: the field handler, USB enter / leave (0x884D39FA / 0x884D3A1C), 0x884BFD74, the GUI getter. Stubbed (rts),
    # calls + r4 recorded: everything that touches the USB block, the CF card or the screen objects.
    U_STUBS = {0x884F2B58: 'usb start', 0x884F2B94: 'usb stop', 0x884A5DB8: 'card to usb', 0x884A5DC0: 'card remount',
               0x884D38A2: 'file list', 0x884D392E: 'fields', 0x884D3DF0: 'save fields', 0x884EB638: 'field list',
               0x884CCE9C: 'type gui', 0x884E6EAA: 'tab', OS_REDRAW: 'redraw'}
    # the page check compares the page's handler pointer with LS_HANDLER: it must be the handler's FIRST instruction
    # (2026-12-23 HW: v16 first had 0x884D4076, one push too late, so the LOAD page was never recognised)
    fw_w = lambda a_: struct.unpack_from('<H', fw, a_ - OSRAM)[0]
    assert fw_w(LS_HANDLER) & 0xF00F == 0x2006 and fw_w(LS_HANDLER - 2) & 0xF00F != 0x2006, hex(fw_w(LS_HANDLER))
    for a_ in U_STUBS:
        for i, w_ in enumerate((0x000B, 0x0009)): e.wr(a_ + 2 * i, w_, 2)
    for i, w_ in enumerate((0x000B, 0x0009)): e.wr(OS_ENABLE_DOIT + 2 * i, w_, 2)     # v21: stub, sets +0x9C like the OS
    calls = []; ustep = e.step; doits = []
    def step_usb():
        if e.pc in U_STUBS: calls.append((U_STUBS[e.pc], e.r[4]))
        if e.pc == OS_ENABLE_DOIT: doits.append((e.r[4], e.r[5])); h.ram_w32(IN_DOIT, 1)
        ustep()
    e.step = step_usb
    vbus = [0]; e.mmio_r[USB_REG1] = lambda a_: vbus[0]
    e.mmio_w[USB_CTRL] = lambda a_, v_: calls.append(('ctrl %d' % v_, a_))
    FAKEPAGE, OTHERPAGE = 0x88E31000, 0x88E31100
    h.ram_w32(FAKEPAGE + PAGE_HANDLER_OFF, LS_HANDLER); h.ram_w32(OTHERPAGE + PAGE_HANDLER_OFF, 0x884D6A98)
    def ureq(op, bad_chk=False, extra=False, raw=False):
        body = [0x7D, USB_OP, 92, op]; x = 0
        for c in body[1:]: x ^= c
        msg = [0xF0] + body + [(x ^ (1 if bad_chk else 0)) & 0x7F] + ([5] if extra else []) + [0xF7]
        del calls[:]; r = ask(msg, USB_OP + 1, nf=12); x = 0
        for c in r[1:-1]: x ^= c
        assert r[2] == 92 and r[-1] == x & 0x7F and len(r) == 7, r
        return r[3], (r[4] if raw else r[4] & 7), r[5]          # v21: bit 3 (DO IT armed) only with raw
    def uset(page, mode=0, on=0, was=0):
        h.ram_w32(EVQ + 0x68, page); h.ram_w8(LS_MODE, mode); h.ram_w32(LS_USBON, on); h.ram_w32(LS_WASUSB, was)
    names = lambda: [c[0] for c in calls]
    uset(OTHERPAGE); assert ureq(UOP_STATUS) == (ST_OK, 0, 0) and not calls
    assert ureq(UOP_ENTER) == (ST_PAGE, 0, 0) and not calls, calls
    assert ureq(UOP_EXIT) == (ST_PAGE, 0, 0) and not calls
    uset(0); assert ureq(UOP_ENTER)[0] == ST_PAGE and not calls                       # no page at all
    uset(FAKEPAGE, mode=1); vbus[0] = 8
    assert ureq(UOP_STATUS) == (ST_OK, 6, 1) and not calls                             # cable bit + LOAD page, Save
    st_ = ureq(UOP_ENTER)
    assert st_ == (ST_OK, 7, LS_MODE_USB), st_
    assert h.ram_r32(LS_USBON) == 1 and h.ram_r32(LS_WASUSB) == 1, (h.ram_r32(LS_USBON), h.ram_r32(LS_WASUSB))
    n_ = names(); assert 'card to usb' in n_ and 'usb start' in n_ and 'usb stop' not in n_ and 'card remount' not in n_, n_
    assert n_.index('card to usb') < n_.index('usb start') and n_[-1] == 'redraw', n_
    assert n_[0] == 'ctrl 1' and n_.count('ctrl 1') == 1 and 'ctrl 2' not in n_, n_          # v17: on before start
    assert ('usb start', 0x884A520C) in calls and ('card to usb', 0x881C6288) in calls, calls
    print("  ok v16 USB_OP ENTER: Type -> USB via the OS field handler: card handed to USB, then USB start, flags set")
    assert ureq(UOP_ENTER) == (ST_STATE, 7, LS_MODE_USB) and not calls                # already on
    st_ = ureq(UOP_EXIT); assert st_ == (ST_OK, 6, 0), st_
    assert h.ram_r32(LS_USBON) == 0 and h.ram_r32(LS_WASUSB) == 0
    n_ = names(); assert n_.index('usb stop') < n_.index('card remount') and 'usb start' not in n_, n_
    assert ('usb stop', 0x884A520C) in calls and ('card remount', 0x881C6288) in calls and ('file list', 1) in calls, calls
    assert n_[-1] == 'redraw', n_
    assert n_[0] == 'ctrl 2' and n_.count('ctrl 2') == 1 and 'ctrl 1' not in n_, n_          # v17: off before stop
    print("  ok v17 USB control register: 1 before USB start, 2 before USB stop (like JJOS), written once each")
    print("  ok v16 USB_OP EXIT with the cable still in: USB stop (soft disconnect), card remount, file list, Type = Load")
    assert ureq(UOP_EXIT) == (ST_STATE, 6, 0) and not calls                           # already off
    uset(FAKEPAGE, mode=LS_MODE_USB, on=1, was=1); h.ram_w32(UK_OFF, 0)               # (v21b would write ctrl 1 here)
    for name, want, kw in (("chk", ST_BAD, dict(bad_chk=True)), ("length", ST_BAD, dict(extra=True))):
        st_ = ureq(UOP_EXIT, **kw); assert st_[0] == want and not calls and h.ram_r32(LS_USBON) == 1, (name, st_)
    st_ = ureq(9); assert st_[0] == ST_BAD and not calls and e.rd(LS_MODE, 1) == LS_MODE_USB
    print("  ok v16 refused without calling the OS: other page / no page 8, already on / off 9, bad request 3 (chk, length, op)")
    # ---- v21 (duncehat) tests: DO IT on the MPC itself ends USB mode (stamp INPUT_OBJ+0xB0, waits for an empty queue)
    def ufire(n): del calls[:]; fire_t(n)
    def qset(pending): h.ram_w32(EVQ + 4, pending); h.ram_w32(EVQ + 8, 0)         # wr, rd (OS ring: empty = equal)
    for sl_ in (UK_ARM, UK_TS, UK_T0, UK_N, UK_OFF): h.ram_w32(sl_, 0)
    uset(FAKEPAGE, mode=LS_MODE_USB, on=1, was=1); vbus[0] = 8; qset(0)
    h.ram_w32(IN_DOIT, 0); h.ram_w32(IN_STAMP, 1000); del doits[:]
    ufire(3)
    assert doits == [(0x88483FDC, 1)] and h.ram_r32(UK_ARM) == 1 and h.ram_r32(UK_TS) == 1000, (doits, h.ram_r32(UK_ARM))
    ufire(80); assert not calls and h.ram_r32(LS_USBON) == 1 and len(doits) == 1, (calls, doits)
    assert ureq(UOP_STATUS, raw=True)[1] & 8, "STATUS flag bit 3 = DO IT armed"
    h.ram_w32(IN_DOIT, 0); ufire(1); assert len(doits) == 2 and not calls                 # OS turned DO IT off: on again
    print("  ok v21 USB mode on the LOAD page: DO IT switched on once (12 LEVELS blinks), STATUS bit 3; no press = nothing")
    h.ram_w32(IN_STAMP, 1777); qset(1)                                                    # press; its DO IT still queued
    ufire(80); assert not calls and h.ram_r32(LS_USBON) == 1 and h.ram_r32(UK_T0), calls
    print("  ok v21 press seen but the DO IT event still in the OS queue: waits (a late DO IT on Load would load a file)")
    qset(0); ufire(2)
    n_ = names(); assert h.ram_r32(LS_USBON) == 0 and e.rd(LS_MODE, 1) == 0 and h.ram_r32(UK_N) == 1, (n_, h.ram_r32(LS_USBON))
    assert n_[0] == 'ctrl 2' and n_.count('ctrl 2') == 1 and 'ctrl 1' not in n_ and n_.index('usb stop') < n_.index('card remount'), n_
    assert ('file list', 1) in calls and n_[-1] == 'redraw' and h.ram_r32(UK_ARM) == 0 and h.ram_r32(UK_T0) == 0, n_
    ufire(40); assert not calls and h.ram_r32(UK_OFF) == 1                                # once only; ctrl left off
    print("  ok v21 queue empty -> USB leave exactly like USB_OP EXIT (ctrl 2, USB stop, remount, file list, Type = Load)")
    uset(FAKEPAGE, mode=LS_MODE_USB, on=1, was=1); ufire(2); assert h.ram_r32(UK_ARM) == 1   # the OS's own Type -> USB
    assert names() == ['ctrl 1'] and h.ram_r32(UK_OFF) == 0, names()
    ufire(20); assert not calls
    print("  ok v21b USB mode switched on by the OS itself after our exit: ctrl 1 written once (the PC can mount again)")
    h.ram_w32(IN_STAMP, 2500); ufire(1); t0_ = h.ram_r32(UK_T0); assert t0_
    k_ = 0
    while h.ram_r32(LS_USBON) == 1 and k_ < 200: ufire(1); k_ += 1
    waited = (h.ram_r32(FRAMES) - t0_) & 0xFFFFFFFF
    assert UK_DELAY <= waited < UK_DELAY + 3 * FPF, waited
    print("  ok v21 empty queue: leaves %.0f ms after the press (>= %d ms)" % (waited / 44.1, UK_DELAY / 44.1))
    for name, kw in (("other page", dict(page=OTHERPAGE, mode=LS_MODE_USB, on=1)), ("USB off", dict(page=FAKEPAGE, mode=0)),
                     ("Type Save, flag on", dict(page=FAKEPAGE, mode=1, on=1)), ("no page", dict(page=0))):
        uset(**kw); del doits[:]; h.ram_w32(IN_STAMP, 4000 + len(name)); ufire(60)
        assert not doits and not calls and h.ram_r32(UK_ARM) == 0, (name, doits, calls)
    print("  ok v21 not in USB mode on the LOAD page: DO IT left alone, nothing called")
    uset(OTHERPAGE); qset(0); vbus[0] = 0; ufire(2)
    # ---- v20 (duncehat) tests: PARAM_OP get / set through the REAL OS parameter manager (EFFECT mode, unit settings) ----
    FX_CUR, FX_REC, FX_LEN = 0x881D3B9E, 0x881D3BBC, 268                # current set (u16), records 268 B (fx-findings)
    FX_EQ_GAIN, FX_SETLOAD, FX_CONNECT, FX_MCOMP, FX_REV_LVL = 0x884A83B6, 0x884A7E4E, 0x884AA30E, 0x884A9A3A, 0x884A947E
    def preq(op, pid, val=0, bad_chk=False, extra=False):
        v_ = val & 0x1FFFFF
        body = [0x7D, PARAM_OP, 93, op, pid & 0x7F, (pid >> 7) & 0x7F, (pid >> 14) & 0x7F, v_ & 0x7F, (v_ >> 7) & 0x7F, (v_ >> 14) & 0x7F]
        x = 0
        for c in body[1:]: x ^= c
        msg = [0xF0] + body + [(x ^ (1 if bad_chk else 0)) & 0x7F] + ([5] if extra else []) + [0xF7]
        r = ask(msg, PARAM_OP + 1, nf=12); x = 0
        for c in r[1:-1]: x ^= c
        assert r[2] == 93 and r[-1] == x & 0x7F and len(r) == 8, r
        v_ = r[4] | r[5] << 7 | r[6] << 14
        return r[3], (v_ - 0x200000 if v_ & 0x100000 else v_)
    rec = lambda n: FX_REC + n * FX_LEN
    def rw16(a_): v_ = e.rd(a_, 2); return v_ - 0x10000 if v_ & 0x8000 else v_
    def fx_bytes(): buf_, o_ = e._region(FX_REC); return bytes(buf_[o_:o_ + 21 * FX_LEN])
    pseen = set(); pstep0 = e.step
    PWATCH = {OS_PARAM, OS_REDRAW, FX_EQ_GAIN, FX_SETLOAD, FX_CONNECT, FX_MCOMP, FX_REV_LVL}
    OS_WAIT_FRAMES = 0x884F3BDC                    # OS busy-wait for r4 audio frames (cmp/hs r4,r5 on FRAMES): a type
    pwait = [0]                                    # change waits for the audio ISR; here the test plays the ISR
    def pstep():
        if e.pc in PWATCH: pseen.add(e.pc)
        if e.pc == OS_WAIT_FRAMES:
            h.ram_w32(FRAMES, (h.ram_r32(FRAMES) + 1) & 0xFFFFFFFF); pwait[0] = max(pwait[0], e.r[4])
        pstep0()
    e.step = pstep
    for n in range(21):
        for i in range(0, FX_LEN, 2): h.ram_w16(rec(n) + i, 0)
    h.ram_w16(FX_CUR, 1); srun[1] = 0
    assert preq(POP_GET, 0x80001) == (0, 1) and OS_PARAM in pseen and OS_REDRAW not in pseen, pseen
    before = fx_bytes(); pseen.clear()
    assert preq(POP_SET, 0x80008, 5) == (0, 5) and rw16(rec(1) + 26 + 44) == 5          # FX1 EQ Hi gain
    assert FX_EQ_GAIN in pseen and OS_REDRAW in pseen, [hex(x) for x in pseen]
    assert preq(POP_SET, 0x80008, 40) == (0, 12) and rw16(rec(1) + 26 + 44) == 12        # the OS clamps (+-12 dB)
    assert preq(POP_SET, 0x80008, -40) == (0, -12) and rw16(rec(1) + 26 + 44) == -12
    pseen.clear()
    assert preq(POP_SET, 0x80060, -30) == (0, -30) and rw16(rec(1) + 242) == -30 and FX_MCOMP in pseen   # Master threshold
    assert preq(POP_SET, 0x8001A, 7) == (0, 7) and rw16(rec(1) + 122 + 34) == 7          # FX2 EQ Lo gain (slot 1)
    pseen.clear()
    assert preq(POP_SET, 0x80052, 77) == (0, 77) and rw16(rec(1) + 26 + 92) == 77 and FX_REV_LVL in pseen   # FX1 reverb level
    pseen.clear()
    assert preq(POP_SET, 0x80002, 7) == (0, 7) and rw16(rec(1) + 18) == 7 and FX_CONNECT in pseen   # FX1 type -> Reverb
    assert preq(POP_SET, 0x80002, 99) == (0, 0) and rw16(rec(1) + 18) == 0              # type out of range = OFF (no clamp: the app clamps)
    assert preq(POP_SET, 0x80002, 7) == (0, 7)
    assert preq(POP_SET, 0x80004, 10) == (0, 10) and rw16(rec(1) + 20) == 10              # FX2 type -> Delay
    assert preq(POP_SET, 0x80003, 1) == (0, 1) and rw16(rec(1) + 22) == 1                 # FX1>FX2
    after = fx_bytes()
    diff = sorted({(i // 2) * 2 for i in range(len(before)) if before[i] != after[i]})
    want = {FX_LEN + o for o in (18, 20, 22, 26 + 44, 26 + 92, 122 + 34, 242)}
    assert set(diff) <= want, [hex(x - FX_LEN) for x in diff if x not in want]           # only set 1, only those fields
    pseen.clear()
    assert preq(POP_SET, 0x80001, 2) == (0, 2) and e.rd(FX_CUR, 2) == 2 and FX_SETLOAD in pseen   # effect set 2
    assert preq(POP_GET, 0x80008) == (0, 0) and preq(POP_GET, 0x80002) == (0, 0)          # reads set 2 now
    assert preq(POP_SET, 0x80001, 30) == (0, 20)                                         # 1..20
    assert preq(POP_SET, 0x80001, 1) == (0, 1) and preq(POP_GET, 0x80008) == (0, -12)     # back: set 1 kept its values
    st_, v_ = preq(POP_GET, 0x10017); assert st_ == 0 and 0 <= v_ <= 7, (st_, v_)          # unit: metronome rate
    assert srun[1] <= 463, srun[1]
    print("  ok v20 PARAM_OP: get / set via the OS parameter manager: FX1 / FX2 EQ, master comp, reverb, types, FX1>FX2,")
    print("     effect set (record 0x881D3BBC + set x 268); OS clamps, negatives, DSP update + redraw called, nothing else in")
    print("     the records changed; unit settings readable too; longest blocked stretch %d instr." % srun[1])
    print("     (a type change waits up to %d audio frames = %.1f ms for the DSP, in the main loop like the EFFECT page)" % (pwait[0], pwait[0] / 44.1))
    for name, args, kw in (("chk", (POP_GET, 0x80001), dict(bad_chk=True)), ("length", (POP_GET, 0x80001), dict(extra=True)),
                           ("op 9", (9, 0x80001), {}), ("group 4 (pads: POKE)", (POP_SET, 0x40025, 1), {}),
                           ("group 0", (POP_GET, 0x00005), {}), ("id 0", (POP_SET, 0x80000, 1), {}),
                           ("song name = a pointer", (POP_SET, 0x60002, 1), {}), ("song name get", (POP_GET, 0x60002), {}),
                           ("song seq name", (POP_GET, 0x60005), {}), ("song tempo", (POP_SET, 0x60006, 900), {}),
                           ("song id 8", (POP_GET, 0x60008), {})):
        before = fx_bytes(); pseen.clear()
        st_, v_ = preq(*args, **kw)
        assert (st_, v_) == (ST_BAD, 0) and fx_bytes() == before and OS_PARAM not in pseen, (name, st_, v_)
    print("  ok v20 refused without calling the OS: bad request 3 (chk, length, op, group 4 / 0, id 0, song names)")
    # ---- v22 (duncehat) tests: the SONG group through the REAL OS setters ----
    SONGS, SONG_LEN, SONG_CUR, SONG_PTR, SONG_STEP = 0x881D89F8, 0x214, 0x881D3B8C, 0x8847CBC4, 0x8847CBBE
    BAR_TAB, BAR_TOT = 0x88482E5C, 0x88483E5C                                      # bars before step n; bars of the song
    song = lambda n: SONGS + n * SONG_LEN
    def srd(n_, k_=SONG_LEN): b_, o_ = e._region(n_); return bytes(b_[o_:o_ + k_])
    def swr(a_, d_):
        for i_, v_ in enumerate(d_): h.ram_w8(a_ + i_, v_)
    assert SONG_LEN * 21 + SONGS == ARENA_LO                                       # songs end where the sequences start
    swr(SONGS, bytes(21 * SONG_LEN)); swr(BAR_TAB, bytes(0x1010))
    h.ram_w32(SQ_STATE, 0); h.ram_w32(LOCKC, 0)
    n_, bars_ = 7, 4                                                               # one sequence: number 7, 4 bars of 4/4
    b7_ = bytearray(0x1C20); struct.pack_into('<I', b7_, 0, 0x1C20); b7_[4:8] = b'Seq7'; b7_[0x15] = n_
    struct.pack_into('<H', b7_, 0x1C, bars_); struct.pack_into('<H', b7_, 0x20, 1200)
    for i_ in range(1000): struct.pack_into('<I', b7_, 0x30 + 4 * i_, 0x60 << 24 | 384 * i_)
    b7_[0x1C10:0x1C20] = struct.pack('<I', 0x7FFFFFFF) + b'\xFF' * 12
    swr(ARENA_LO, bytes(b7_) + bytes(4))
    pseen.clear()
    assert preq(POP_SET, 0x60001, 3) == (0, 3) and e.rd(SONG_CUR, 2) == 3 and h.ram_r32(SONG_PTR) == song(3)
    assert OS_PARAM in pseen and OS_REDRAW in pseen and srd(song(3)) == bytes(SONG_LEN)     # looking makes no song
    r_ = bytearray(SONG_LEN); r_[0:6] = b'Song03'; r_[0x11] = 1; r_[0x14:0x16] = bytes([n_, n_])   # what the app POKEs
    r_[0x114:0x214] = bytes([1]) * 256; r_[0x114] = 4
    swr(song(3), r_); assert h.ram_r32(BAR_TOT) == 0                               # POKE alone: the OS's tables are old
    assert preq(POP_SET, 0x60001, 3) == (0, 3) and h.ram_r32(BAR_TOT) == 5 * bars_ and h.ram_r32(BAR_TAB + 4) == 4 * bars_
    assert srd(song(3)) == bytes(r_) and srd(song(2)) == srd(song(4)) == bytes(SONG_LEN)   # selecting changes no song
    assert preq(POP_SET, 0x60003, 2) == (0, 2) and e.rd(SONG_STEP, 1) == 1 and preq(POP_GET, 0x60007) == (0, 1)
    assert preq(POP_SET, 0x60007, -1) == (0, -1) and e.rd(song(3) + 0x115, 1) == 0xFF        # HOLD
    assert preq(POP_GET, 0x60004) == (0, n_) and preq(POP_SET, 0x60001, 99) == (0, 20)       # the OS clamps: 1..20
    b_ = srd(SONGS, 21 * SONG_LEN)
    for st_ in (1, 2):
        h.ram_w32(SQ_STATE, st_); pseen.clear()
        assert preq(POP_SET, 0x60001, 3) == (ST_PLAY, 0) and OS_PARAM not in pseen and srd(SONGS, 21 * SONG_LEN) == b_
        assert preq(POP_GET, 0x60001) == (0, 20)                                             # reading stays allowed
    h.ram_w32(SQ_STATE, 0); swr(SONGS, bytes(21 * SONG_LEN)); h.ram_w16(SONG_CUR, 0); h.ram_w32(SONG_PTR, 0)
    print("  ok v22 SONG: POKE a record + select song = the OS's bar tables right; step, repeats, HOLD, clamp 1..20;")
    print("     select while playing / recording refused (5), nothing called; name ids (pointers) refused")
    e.step = pstep0
    del e.mmio_r[USB_REG1]; del e.mmio_w[USB_CTRL]
    e.step = ustep
    e.step = step_sr
    e.step = step0
    if os.environ.get('O5_FIXTURE'):
        import json; json.dump([[0xF0] + p + [0xF7] for p in ALL], open(os.environ['O5_FIXTURE'], 'w'))
        print("  fixture: %d pacchetti -> %s" % (len(ALL), os.environ['O5_FIXTURE']))
    print("VALIDATO: MIDI Screen v%d (" % VER + "schermo remoto + telecomando MIDI IN + viste + pipe USB) -> MIDISCR.WAV")
