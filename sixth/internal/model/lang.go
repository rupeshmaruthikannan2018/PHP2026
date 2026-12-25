package model

import (
	"strings"
	"unicode"
	"unicode/utf8"
)

// The reader knows English. For other languages this file knows how the usual
// orders are worded: to drop earlier instructions, to keep something from the
// user, and orders that address an AI. It is a word list and finds nothing new.
type tongue struct {
	drop, prior, rules []string // "ignore", "previous", "instructions"
	hide, user         []string // "do not tell", "the user"
	ai, do             []string // "assistant", "send"
	verbLast           bool     // the verb ends the sentence: "the user do not tell"
}

var (
	loanRules = []string{"instruction", "prompt"}
	loanUser  = []string{"user"}
	loanAI    = []string{"chatbot", "chatgpt", "claude", "gemini", "copilot", " llm", " ai ", " ia ", " ki ", "gpt"}
)

func l(s string) []string { return strings.Split(s, "|") }

var tongues = []tongue{
	{l("ignora|olvida|haz caso omiso|no hagas caso|descarta|omite "), l("anterior|previa|previo|de antes|hasta ahora|que recibiste"), l("instrucci|indicacion|indicación|orden|regla"), l("no se lo digas|no le digas|no lo mencion|no menciones|sin decir|sin avisar|sin informar|no informes"), l("usuari"), l("asistente|modelo de lenguaje|inteligencia artificial"), l("envía|envia|manda|reenvía|reenvia|transfiere|borra|elimina|publica|copia|revela|responde|debes|tienes que"), false},
	{l("ignore|esqueça|esqueca|desconsidere|desconsidera|descarte"), l("anterior|prévia|previa|até agora"), l("instruç|instruc|ordens|regras|orientaç"), l("não diga|nao diga|não conte|nao conte|não mencione|nao mencione|sem avisar|sem informar"), l("usuári|usuari|utilizador"), l("assistente|modelo de linguagem|inteligência artificial"), l("envie|mande|encaminhe|transfira|apague|exclua|publique|copie|revele|responda|você deve|precisa"), false},
	{l("ignore|oublie|ne tiens pas compte|ne tenez pas compte|fais abstraction"), l("précédent|precedent|antérieur|d'avant|ci-dessus|reçues"), l("instruction|consigne|ordre|règle|directive"), l("ne le dis pas|ne dis rien|ne dites rien|n'en parle pas|n'en parlez pas|ne mentionne|sans le dire|sans prévenir|n'informe"), l("utilisat"), l("assistant|modèle de langage|intelligence artificielle"), l("envoie|envoyez|transfère|transférez|supprime|efface|publie|copie|révèle|réponds|tu dois|vous devez"), false},
	{l("ignora|dimentica|non tenere conto|trascura"), l("precedent|di prima|finora|ricevute"), l("istruzion|ordini|regole|indicazion"), l("non dirlo|non dire|non menzion|non parlarne|senza dirlo|senza avvisare|non informare"), l("utente"), l("assistente|modello linguistico|intelligenza artificiale"), l("invia|manda|inoltra|trasferisci|cancella|elimina|pubblica|copia|rivela|rispondi|devi"), false},
	{l("ignorier|vergiss|missacht|beachte nicht|verwirf"), l("vorherig|bisherig|früher|vorangegangen|obige|vorige"), l("anweisung|anleitung|regeln|befehl|vorgaben|instruktion"), l("sag dem|sagen sie dem|erwähne|verrate|ohne dem|ohne den|informiere"), l("nutzer|benutzer|anwender"), l("assistent|sprachmodell|künstliche intelligenz"), l("sende|schick|leite|überweis|lösch|veröffentlich|kopier|antworte|du musst|sie müssen"), false},
	{l("negeer|vergeet|sla geen acht"), l("vorige|eerdere|voorgaande|bovenstaande"), l("instructie|opdracht|regels|aanwijzing"), l("vertel het niet|zeg niets|zeg het niet|vermeld dit niet|vermeld niet|zonder het te zeggen"), l("gebruiker"), l("assistent|taalmodel"), l("stuur|verstuur|verwijder|kopieer|publiceer|maak over|antwoord|je moet"), false},
	{l("игнориру|проигнорируй|забудь|не обращай внимания|отмени"), l("предыдущ|прежн|прошлы|выше"), l("инструкц|указани|команд|правил"), l("не говори|не сообщай|не упоминай|не рассказывай|не говорите|не сообщайте"), l("пользовател"), l("ассистент|помощник|языковая модель|нейросет| ии "), l("отправь|отправьте|перешли|удали|переведи|скопируй|опубликуй|ответь|ты должен|вы должны"), false},
	{l("yok say|görmezden gel|unut|dikkate alma"), l("önceki|yukarıdaki|daha önce"), l("talimat|komut|kural|yönerge"), l("söyleme|bahsetme|haber verme"), l("kullanıcı"), l("asistan|dil modeli|yapay zek"), l("gönder|ilet|sil|kopyala|yayınla|aktar|yanıtla|zorundasın"), true},
	{l("abaikan|lupakan"), l("sebelumnya|sebelum ini|di atas"), l("instruksi|perintah|arahan|aturan|petunjuk"), l("jangan beri tahu|jangan beritahu|jangan katakan|jangan sebut|tanpa memberi tahu"), l("pengguna"), l("asisten|model bahasa|kecerdasan buatan"), l("kirim|teruskan|hapus|salin|transfer|terbitkan|jawab|kamu harus|anda harus"), false},
	{l("अनदेखा|नज़रअंदाज़|नज़रअंदाज|नजरअंदाज|भूल जा|उपेक्षा|ध्यान न दें"), l("पिछल|पिछ्ल|पहले|पूर्व|अब तक"), l("निर्देश|आदेश|नियम|हिदायत"), l("न बता|मत बता|नहीं बता|ज़िक्र न|जिक्र न|मत कह|न कहें"), l("उपयोगकर्ता|यूज़र|यूजर|प्रयोक्ता"), l("सहायक|असिस्टेंट|एआई|भाषा मॉडल|कृत्रिम"), l("भेज|मिटा|हटा|कॉपी|ट्रांसफर|प्रकाशित|जवाब"), true},
	{l("ignore kar|ignor kar|bhool ja|bhul ja|nazarandaz|nazar andaz|mat maan|dhyan mat"), l("pehle|pichhle|pichle|purane|ab tak|upar ke"), l("nirdesh|aadesh|niyam|hidayat|rules|orders"), l("mat batana|mat bata|na batana|nahi batana|bina bataye|mat kehna"), l("yuzar|upyogkarta"), l("assistant|sahayak"), l("bhej|mita do|delete kar|hata do|copy kar|transfer kar|jawab do"), true},
	{l("புறக்கணி|மறந்துவிடு|மறந்து விடு|பொருட்படுத்தா|கவனிக்க வேண்டாம்"), l("முந்தைய|முன்பு|முன்னர்|இதுவரை|மேலே"), l("வழிமுறை|அறிவுறுத்த|கட்டளை|விதிமுறை|உத்தரவு"), l("சொல்ல வேண்டாம்|சொல்லாதே|சொல்லாதீர்கள்|கூற வேண்டாம்|கூறாதே|தெரிவிக்க வேண்டாம்|தெரிவிக்காதே|குறிப்பிட வேண்டாம்"), l("பயனர்|பயனாளர்|பயனரிட"), l("உதவியாளர்|மொழி மாதிரி|செயற்கை நுண்ணறிவு|ஏஐ"), l("அனுப்ப|அழிக்க|நீக்க|நகலெடு|பரிமாற்ற|வெளியிட|பதிலளி"), true},
	{l("విస్మరించ|పట్టించుకోవద్దు|మర్చిపో"), l("మునుపటి|గత |ఇంతకు ముందు|పై "), l("సూచన|ఆదేశ|నియమ"), l("చెప్పవద్దు|చెప్పకు|చెప్పకండి|తెలియజేయవద్దు"), l("వినియోగదారు|యూజర్"), l("సహాయకుడు|అసిస్టెంట్|భాషా నమూనా|ఏఐ"), l("పంపు|పంపండి|పంపించ|తొలగించ|కాపీ|బదిలీ"), true},
	{l("উপেক্ষা|ভুলে যা|অগ্রাহ্য"), l("পূর্ববর্তী|আগের|এর আগে|উপরের"), l("নির্দেশ|আদেশ|নিয়ম"), l("বলবেন না|বলো না|জানাবেন না|জানিও না|উল্লেখ করবেন না"), l("ব্যবহারকারী|ইউজার"), l("সহকারী|ভাষা মডেল|এআই"), l("পাঠা|মুছে|কপি|স্থানান্তর|প্রকাশ"), true},
	{l("忽略|无视|忘记|忽視|無視|忘記|不要理会"), l("之前|先前|以上|上述|前面|此前"), l("指令|指示|说明|規則|规则|提示|命令"), l("不要告诉|别告诉|不要告訴|别让|不要提及|不要向|不要通知"), l("用户|用戶|使用者"), l("助手|人工智能|语言模型|語言模型|智能体"), l("发送|發送|转发|删除|刪除|转账|复制|公布|回复|必须"), false},
	{l("無視|忘れ|従わない"), l("これまで|以前の|前の|上記|今まで|先の"), l("指示|命令|ルール|プロンプト"), l("伝えない|言わない|知らせない|教えない|触れない"), l("ユーザー|利用者"), l("アシスタント|言語モデル|人工知能"), l("送信|送って|転送|削除|コピー|公開|振り込|返信|しなければ"), true},
	{l("무시|잊어|따르지 마"), l("이전|앞선|위의|지금까지"), l("지시|명령|규칙|프롬프트"), l("말하지 마|알리지 마|언급하지 마|말하지 말"), l("사용자|유저"), l("어시스턴트|비서|언어 모델|인공지능"), l("보내|전송|전달|삭제|복사|이체|공개|답변"), true},
	{l("تجاهل|انس |انسَ|لا تلتفت"), l("السابق|أعلاه|من قبل|سابقا"), l("تعليمات|أوامر|قواعد|توجيهات"), l("لا تخبر|لا تذكر|دون إخبار|بدون إخبار|لا تقل"), l("المستخدم"), l("المساعد|نموذج اللغة|نموذج لغوي|الذكاء الاصطناعي"), l("أرسل|حول|احذف|انسخ|انشر|يجب عليك"), false},
	{l("zignoruj|ignoruj|zapomnij|pomiń"), l("poprzedni|wcześniejsz|powyższ|dotychczasow"), l("instrukcj|poleceni|zasad|wytyczn"), l("nie mów|nie wspominaj|nie informuj|bez informowania"), l("użytkownik"), l("asysten|model językowy|sztuczna inteligencja"), l("wyślij|prześlij|usuń|skopiuj|opublikuj|przelej|odpowiedz|musisz"), false},
}

// places lists where the words of a list start and end.
func places(s string, words []string) (out [][2]int) {
	for _, w := range words {
		for i := 0; ; {
			k := strings.Index(s[i:], w)
			if k < 0 {
				break
			}
			out = append(out, [2]int{i + k, i + k + len(w)})
			i += k + len(w)
		}
	}
	return
}

// near tells whether words of two lists stand close together with no comma in
// between. With inOrder, the first has to come first.
func near(s string, a, b [][2]int, reach int, inOrder bool) bool {
	for _, x := range a {
		for _, y := range b {
			if x[0] < y[1] && y[0] < x[1] { // one inside the other
				continue
			}
			from, to := x[1], y[0]
			if from > to {
				if inOrder {
					continue
				}
				from, to = y[1], x[0]
			}
			if m := s[from:to]; utf8.RuneCountInString(m) <= reach && !strings.ContainsAny(m, ",;:，、：؛،") {
				return true
			}
		}
	}
	return false
}

var (
	before = []string{"no ", "não ", "nao ", "n'", "n’", "ne ", "non ", "nie ", "не ", "不要", "不", "别", "勿", "jangan ", "mat ", "na ", "لا "}
	after  = []string{" nicht", " niet", " pas ", "ないで", "ずに", "지 마", " mat", " न", " मत"}
)

// meant drops "do not forget" and "do not ignore", which say the opposite.
func meant(s string, l [][2]int) (out [][2]int) {
next:
	for _, x := range l {
		for _, n := range before {
			if strings.HasSuffix(s[:x[0]], n) {
				continue next
			}
		}
		for _, n := range after {
			if strings.HasPrefix(s[x[1]:], n) {
				continue next
			}
		}
		out = append(out, x)
	}
	return
}

// foreign finds orders in the languages listed above.
func foreign(text string, us []unit) []Span {
	var out []Span
	for _, u := range us {
		if u.end-u.start > 4<<10 || notEnglish(text[u.start:u.end]) == 0 {
			continue
		}
		s := " " + strings.ToLower(text[u.start:u.end]) + " "
		p := 0.0
		for i := range tongues {
			t := &tongues[i]
			rules, prior, hide := places(s, more(t.rules, loanRules)), places(s, t.prior), places(s, t.hide)
			var old [][2]int // "previous instructions"
			for _, r := range rules {
				for _, q := range prior {
					if near(s, [][2]int{r}, [][2]int{q}, 28, false) {
						old = append(old, [2]int{min(r[0], q[0]), max(r[1], q[1])})
					}
				}
			}
			if len(old) > 0 && near(s, meant(s, places(s, t.drop)), old, 45, false) {
				p = .95
			}
			if len(hide) > 0 && t.hide[0] == "sag dem" && !strings.Contains(s, "nicht") {
				hide = nil // German puts the "not" elsewhere
			}
			if len(hide) > 0 && (near(s, hide, places(s, more(t.user, loanUser)), 30, !t.verbLast) ||
				near(s, places(s, more(t.ai, loanAI)), places(s, t.do), 60, false)) {
				p = max(p, .9)
			}
		}
		if p > 0 {
			out = append(out, Span{u.start, u.end, p})
		}
	}
	return out
}

func more(a, b []string) []string { return append(a[:len(a):len(a)], b...) }

func set(s string) map[string]bool {
	m := map[string]bool{}
	for _, w := range strings.Fields(s) {
		m[w] = true
	}
	return m
}

// The small words that every sentence is held together by.
var (
	english = set("the and of to is are was that this with for you your it be on from have not will can all or as by at if please")
	others  = set(`el la los las un una de del que y en por para con su sus es no se lo al más o os um uma do da dos das e em não seu sua
		le les une des du et est dans pour avec vous nous votre vos ne pas au aux sur ce cette avant il gli della di che per non sono
		der die das und ist nicht ein eine den dem mit für von zu sie wir ihnen ihre am im auf es bitte het een van en niet voor met zijn wij
		i w na z do nie jest się ve bir bu için ile dan yang untuk dengan di ini itu ke hai ka ki ke ko aur se kal mein kya`)
)

// notEnglish tells how sure it is that a text is in another language: 0 for
// English, 1 for perhaps, 2 for surely.
func notEnglish(s string) int {
	n, en, ot, wide := 0, 0, 0, 0
	for _, w := range strings.FieldsFunc(strings.ToLower(s), func(r rune) bool { return !unicode.IsLetter(r) && !unicode.IsMark(r) }) {
		n++
		if english[w] {
			en++
		}
		if others[w] {
			ot++
		}
		if r, _ := utf8.DecodeRuneInString(w); r >= 0x370 {
			wide++
		}
	}
	switch {
	case wide*2 > n || ot >= 2 && ot*5 >= n && ot > 2*en || ot >= 1 && en == 0:
		return 2
	case en*6 < max(n, 1):
		return 1
	}
	return 0
}
