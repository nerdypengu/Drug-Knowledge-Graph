TUGAS FINAL PROJECT: Graph Retrieval-Augmented Generation (GraphRAG)
Program Magister (S2) — Semester Ganjil 2026/202

A. Deskripsi dan Tujuan
Pada tugas ini mahasiswa membangun sistem tanya-jawab berbasis Graph Retrieval-Augmented Generation (GraphRAG) [1] menggunakan dataset publik, lalu memvalidasinya dengan 10 pertanyaan yang mewakili skenario pengujian. Hasil dibandingkan dengan LLM tanpa RAG [2], dinilai dengan Exact Match, Hit@1, Accuracy (LLM-as-judge), serta jumlah token tanpa dan dengan RAG.

B. Ruang Lingkup Teknis
Dua konfigurasi dibandingkan: (a) tanpa RAG (LLM saja) dan (b) GraphRAG.
GraphRAG mencakup konstruksi graf, indexing, retrieval berbasis graf (misalnya ekspansi hop, subgraf, atau ringkasan komunitas), dan generasi jawaban oleh LLM.
LLM generator yang sama dan parameter dekoding yang sama (disarankan temperature 0) untuk kedua konfigurasi.
Satu studi ablasi sederhana (misalnya jumlah hop atau ukuran konteks yang diambil).
Sebutkan nama model, versi, dan parameter LLM generator maupun LLM judge.
C. Struktur Laporan
Laporan memakai berkas templat Templat_Laporan_GraphRAG.docx (lampiran tugas di Moodle) dan dikumpulkan dalam format .docx. Halaman sampul memuat judul, identitas, tautan GitHub, dan tautan video Zoom.

Bab 1 — Latar Belakang
Konteks dan motivasi: keterbatasan RAG berbasis vektor dan peran struktur graf [1], [7], [8].
Tujuan dan kontribusi (3–4 butir).
Panjang yang disarankan: 1 halaman, minimal 3 sitasi.
Bab 2 — Penelitian Terkait
Bahas tepat lima penelitian terkait (disarankan terbit 2020–2026, minimal tiga berupa makalah konferensi atau jurnal bereputasi) dalam tabel berikut, lalu tambahkan paragraf sintesis yang membandingkan kelimanya dan menyatakan celah yang diisi proyek Anda. Baris contoh hanya ilustrasi format.

Studi	Dataset	Metode	Metrik	Domain
[1] Edge et al., 2024 (contoh format)	Korpus teks percakapan podcast dan berita (lihat makalah)	Ekstraksi graf entitas dengan LLM, deteksi komunitas, ringkasan komunitas, jawaban map-reduce	Perbandingan berpasangan oleh LLM (comprehensiveness, diversity, empowerment)	Query-focused summarization pada korpus teks
[..] ... (isi)	 	 	 	 
[..] ... (isi)	 	 	 	 
[..] ... (isi)	 	 	 	 
[..] ... (isi)	 	 	 	 
 

Catatan: baris contoh wajib diganti dengan studi pilihan Anda. Isi sel harus diverifikasi langsung dari makalah aslinya.

Bab 3 — Metodologi
Formulasi masalah dan notasi (graf G=(V,E), query, jawaban).
Dataset: sumber, statistik (jumlah simpul, sisi, query), pembagian data, dan praproses.
Konstruksi graf dan indexing (prompt ekstraksi, model, pemfilteran, ringkasan komunitas bila dipakai).
Modul retrieval graf (pemilihan entitas awal, ekspansi hop, penilaian dan pemangkasan subgraf).
Modul generasi: prompt, serialisasi subgraf ke teks, LLM yang dipakai; konfigurasi tanpa RAG sebagai pembanding.
Prosedur validasi 10 pertanyaan, LLM-as-judge, perhitungan metrik, dan penghitungan token (lihat Bagian D).
Diagram alur pipeline (wajib satu gambar) dan pseudocode ringkas.
Bab 4 — Hasil dan Pembahasan
Tabel 10 pertanyaan validasi beserta jawaban emas dan jawaban setiap konfigurasi.
Tabel metrik EM, Hit@1, dan Accuracy (LLM-as-judge) untuk kedua konfigurasi.
Tabel jumlah token per pertanyaan tanpa RAG dan dengan RAG, rata-rata, serta selisih persentase.
Tingkat kesesuaian vonis LLM judge dengan pemeriksaan manual dan analisis kesalahan.
Hasil ablasi, keterbatasan (termasuk ukuran sampel kecil), dan jawaban atas setiap RQ.
Seluruh tabel dan grafik dibuat dari keluaran kode di repositori, bukan diketik manual.
Daftar Pustaka
Format IEEE, nomor urut berdasarkan kemunculan pertama dalam teks, sitasi dalam teks berbentuk [n]. Minimal 12 pustaka, termasuk dataset dan metode yang dipakai. Contoh rujukan IEEE ada di bagian akhir halaman ini.

D. Protokol Validasi 10 Pertanyaan
D.1 Pemilihan 10 pertanyaan
Ambil 10 pertanyaan dari set uji dataset terpilih yang mewakili ragam skenario. Pemilihan dilakukan terstratifikasi dengan seed acak yang dicatat (bukan memilih pertanyaan yang mudah), dan daftar ID pertanyaan disimpan di repositori. Komposisi minimum:

No	Tipe skenario	Pertanyaan (isi dari dataset)	Jawaban emas / ID dataset
1	Fakta satu hop	 	 
2	Fakta satu hop	 	 
3	Fakta satu hop	 	 
4	Multi-hop (2 hop)	 	 
5	Multi-hop (2 hop)	 	 
6	Multi-hop (2 hop)	 	 
7	Multi-hop (3 hop atau lebih)	 	 
8	Perbandingan dua entitas	 	 
9	Jawaban lebih dari satu entitas (daftar/agregasi)	 	 
10	Pertanyaan dengan kendala (tahun, jenis, atau syarat lain)	 	 
 

Jika dataset terpilih tidak memiliki salah satu tipe, ganti dengan tipe terdekat dan jelaskan alasannya di Bab 3. Karena hanya 10 pertanyaan, hasil bersifat indikatif dan tidak dapat diklaim signifikan secara statistik; hal ini wajib dinyatakan pada keterbatasan.

D.2 Metrik berbasis aturan: EM dan Hit@1
Normalisasi jawaban sebelum membandingkan (huruf kecil, hapus tanda baca dan artikel, rapikan spasi) mengikuti praktik SQuAD [9]. Untuk pertanyaan dengan banyak jawaban emas, ambil skor tertinggi terhadap jawaban emas yang tersedia, kecuali ditentukan lain oleh dataset.

Metrik	Definisi	Perhitungan
Exact Match (EM)	Bernilai 1 bila jawaban prediksi setelah normalisasi sama persis dengan salah satu jawaban emas, selain itu 0.	EM = (jumlah pertanyaan dengan EM=1) / 10
Hit@1	Bernilai 1 bila jawaban teratas (top-1) yang diberikan model benar, yaitu terdapat pada himpunan jawaban emas. Untuk jawaban berupa daftar, ambil entitas pertama yang disebut model sebagai jawaban utama.	Hit@1 = (jumlah pertanyaan dengan top-1 benar) / 10
Accuracy	Proporsi pertanyaan yang dinilai "benar" oleh LLM-as-judge (kesetaraan makna, bukan kesamaan huruf).	Accuracy = (jumlah vonis benar) / 10
 

D.3 Penilaian LLM-as-judge
Penilaian LLM-as-judge [10] dipakai untuk menangkap jawaban yang benar secara makna tetapi berbeda penulisan (sinonim, singkatan, format tanggal). Ketentuan:

Model judge berbeda dari LLM generator (disarankan dari keluarga model yang berbeda), temperature 0, dan versinya dicatat.
Judge diberi pertanyaan, jawaban emas, dan jawaban model; identitas konfigurasi (tanpa RAG atau GraphRAG) disembunyikan dan urutan penilaian diacak untuk mengurangi bias.
Keluaran judge berformat JSON: {"verdict": "benar" atau "salah", "reason": "satu kalimat"}; prompt lengkap disimpan di repositori (contoh di Lampiran C).
Mahasiswa memeriksa secara manual seluruh 20 vonis (10 pertanyaan x 2 konfigurasi) dan melaporkan persentase kesesuaian serta contoh vonis yang diperbaiki. Bias dan keterbatasan LLM judge dibahas dengan merujuk [10].
Penilaian kualitas konteks dengan kerangka seperti RAGAs [11] bersifat opsional.
D.4 Perhitungan token tanpa dan dengan RAG
Untuk setiap pertanyaan, hitung token yang dikirim ke dan dihasilkan oleh LLM generator pada konfigurasi tanpa RAG dan dengan RAG (GraphRAG).

Besaran	Definisi
Token masuk (input)	Seluruh teks prompt: instruksi sistem + pertanyaan; pada konfigurasi dengan RAG ditambah konteks hasil retrieval (teks subgraf, entitas/relasi, atau ringkasan komunitas).
Token keluar (output)	Token jawaban yang dihasilkan LLM generator.
Total token	Token masuk + token keluar per pertanyaan; laporkan juga rata-rata atas 10 pertanyaan.
Selisih/overhead	(Total dengan RAG − Total tanpa RAG) / Total tanpa RAG x 100%.
 

Gunakan angka usage yang dikembalikan API (prompt_tokens, completion_tokens) bila tersedia; bila memakai model lokal, hitung dengan tokenizer model yang sama untuk semua konfigurasi.
Instruksi sistem dan format jawaban dibuat identik pada semua konfigurasi agar selisih token berasal dari konteks retrieval saja.
Contoh penghitungan dengan tokenizer (sesuaikan dengan model yang dipakai):
import tiktoken
enc = tiktoken.get_encoding("cl100k_base")   # ganti sesuai model
n_in  = len(enc.encode(prompt_text))
n_out = len(enc.encode(answer_text))
total = n_in + n_out
D.5 Tabel hasil yang wajib disajikan di Bab 4
Tabel 1. Ringkasan metrik pada 10 pertanyaan.

Konfigurasi	EM	Hit@1	Accuracy (judge)
Tanpa RAG (LLM saja)	 	 	 
GraphRAG	 	 	 
 

Tabel 2. Jumlah token per pertanyaan, tanpa RAG dan dengan RAG (GraphRAG).

No	Masuk (tanpa)	Keluar (tanpa)	Total (tanpa)	Masuk (dengan)	Keluar (dengan)	Total (dengan)	Selisih (%)
1	 	 	 	 	 	 	 
2	 	 	 	 	 	 	 
3	 	 	 	 	 	 	 
4	 	 	 	 	 	 	 
5	 	 	 	 	 	 	 
6	 	 	 	 	 	 	 
7	 	 	 	 	 	 	 
8	 	 	 	 	 	 	 
9	 	 	 	 	 	 	 
10	 	 	 	 	 	 	 
Rata-rata	 	 	 	 	 	 	 
 

Selain tabel di laporan, simpan berkas results/per_question.csv di repositori yang memuat untuk setiap pertanyaan dan konfigurasi: ID pertanyaan, jawaban emas, jawaban model, EM, F1, Hit@1, vonis judge dan alasannya, token masuk/keluar.

E. Ketentuan Sitasi dan Comment pada Dokumen
Setiap pernyataan faktual yang bersumber dari sebuah makalah pada Bab 1–3 wajib diberi sitasi IEEE dan comment Word (Review > New Comment) yang menunjukkan bagian makalah pendukungnya. Tujuannya agar dosen dapat memverifikasi bahwa pernyataan di laporan sesuai dengan sumbernya.

Isi setiap comment wajib memuat:

nomor referensi [n] dan lokasi pada makalah (bagian/subbab, nomor halaman, gambar, atau tabel);
kutipan asli singkat dari bagian makalah yang mendukung (maksimal satu kalimat pendek, dalam tanda kutip), atau nilai angka yang dirujuk;
penjelasan satu atau dua kalimat bagaimana bagian tersebut mendukung pernyataan di laporan.
Comment dipasang pada kalimat atau frasa yang disitasi (blok teks dipilih terlebih dahulu). Satu comment untuk satu pernyataan; sitasi tanpa comment dinilai tidak lengkap. Jangan menempelkan paragraf utuh dari makalah. Seluruh comment dipertahankan pada berkas yang dikumpulkan.

Contoh penerapan
Kalimat di laporan: RAG berbasis pencarian vektor kurang sesuai untuk pertanyaan global yang menuntut pemahaman seluruh korpus [1].

Comment Word pada kalimat tersebut:

Referensi: [1] Edge et al. (2024), bagian Abstract.
Kutipan pendukung (asli, singkat): RAG "fails on global questions directed at an entire text corpus".
Penjelasan: Penulis [1] menyatakan RAG vektor biasa tidak cocok untuk pertanyaan global (mis. tema utama seluruh korpus) karena tugas itu berupa query-focused summarization, bukan retrieval eksplisit.

Peringatan integritas: kutipan dan lokasi pada comment harus sesuai dengan makalah asli. Comment yang mengarang kutipan atau lokasi dikategorikan pelanggaran akademik. Contoh di atas hanya ilustrasi format; mahasiswa tetap harus mencocokkannya dengan PDF sumber.

F. Repositori GitHub
Tautan repositori dicantumkan pada halaman sampul laporan dan pada Bab 3 serta Bab 4. Repositori harus bersifat publik (atau diberikan akses ke akun dosen) sampai nilai diumumkan, dan hash commit terakhir sebelum batas waktu dicatat dalam laporan.

Isi repositori	Ketentuan
README.md	Deskripsi proyek, diagram pipeline, cara instalasi, perintah untuk membangun indeks dan menjalankan evaluasi, tabel hasil, tautan video demo, dan lisensi.
Kode sumber	Terstruktur (src/, configs/, scripts/), dapat dijalankan ulang dari awal.
Lingkungan	requirements.txt atau environment.yml dengan versi paket dan versi Python.
Data	Jangan mengunggah dataset besar; sediakan skrip unduh dan praproses serta tautan sumber dataset. Daftar ID 10 pertanyaan dan seed dimasukkan.
Hasil	results/per_question.csv, prompt LLM generator dan judge, log pemanggilan (termasuk token), serta skrip pembuat Tabel 1 dan 2.
Kredensial	Dilarang menyimpan kunci API atau token pada repositori; gunakan berkas .env yang tidak ikut di-commit.
Riwayat commit	Commit bermakna dan bertahap; pada tim, kedua anggota memiliki commit.
 

G. Video Demo (Rekaman Zoom)
Video demo direkam menggunakan Zoom dan wajah mahasiswa harus tampak sepanjang rekaman sehingga identitas pengerjaan dapat diverifikasi. Video tanpa wajah yang terlihat tidak dinilai (nilai komponen video = 0).

Aspek	Ketentuan
Durasi	7–10 menit (tim: tiap anggota tampil dan berbicara).
Wajah	Kamera aktif dan wajah terlihat jelas selama seluruh rekaman, termasuk saat berbagi layar. Gunakan pengaturan rekaman Zoom "Record active speaker with shared screen" atau "Record gallery view with shared screen" agar thumbnail wajah ikut terekam.
Tampilan	Berbagi layar untuk menunjukkan repositori, terminal, dan hasil; resolusi yang terbaca.
Rekaman	Rekam ke cloud atau lokal lalu unggah unlisted youtube
Isi	(1) perkenalan dan tujuan (1 menit); (2) penelusuran repositori dan arsitektur GraphRAG (2 menit); (3) demo langsung satu pertanyaan dari 10 pertanyaan validasi tanpa RAG dan dengan GraphRAG, menampilkan jawaban dan jumlah token keduanya (3 menit); (4) ringkasan Tabel 1 dan 2 serta vonis judge (2 menit); (5) keterbatasan dan penutup (1 menit).
Keaslian	Demo dijalankan langsung (live) dari kode di repositori, bukan tangkapan layar statis; tampilkan nama dan versi model.
 

H. Format Penulisan Laporan
Gunakan Templat_Laporan_GraphRAG.docx: A4, Times New Roman 12 pt, spasi 1,5, margin kiri 3 cm dan sisi lain 2,5 cm.
Gambar dan tabel diberi nomor dan keterangan, serta dirujuk dalam teks.
Panjang isi (Bab 1–4) sekitar 12–20 halaman, di luar sampul dan daftar pustaka.
Nama berkas: NRP_NamaLengkap_FinalProject_GraphRAG.docx.
I. Rubrik Penilaian
Komponen	Bobot	Indikator utama
Bab 1 Latar belakang	10	Masalah jelas, RQ terukur, motivasi didukung sitasi
Bab 2 Penelitian terkait	10	Lima studi tepat, tabel lengkap dan akurat, sintesis serta celah penelitian
Bab 3 Metodologi	20	Desain GraphRAG benar dan reprodusibel; protokol validasi, judge, dan token jelas
Bab 4 Hasil dan pembahasan	25	Tabel 1 dan 2 benar dan konsisten dengan kode; kesesuaian judge; analisis kesalahan dan keterbatasan
Repositori GitHub	10	Struktur, README, kemampuan dijalankan ulang, results/per_question.csv
Video demo Zoom	15	Wajah tampil sepanjang video, demo langsung, kejelasan penyampaian
Sitasi IEEE dan comment	10	Format IEEE benar, comment akurat dan lengkap pada setiap sitasi
Total	100	 
 

J. Etika Akademik dan Penggunaan AI
Alat AI (termasuk LLM) boleh dipakai untuk membantu kode dan penyuntingan bahasa, tetapi wajib disebutkan pada Bab 3 beserta tujuannya.
Mahasiswa bertanggung jawab atas kebenaran seluruh klaim, angka, dan kutipan; dosen dapat meminta penjelasan lisan atas kode dan hasil.
Pemilihan pertanyaan yang sengaja memihak, data atau hasil rekaan, plagiarisme, dan comment sitasi yang tidak sesuai sumber berakibat nilai nol pada komponen terkait dan tindak lanjut sesuai peraturan akademik.
Lampiran A. Daftar Periksa Pengumpulan
Laporan .docx berisi Bab 1–4 dan daftar pustaka IEEE.
Tabel Bab 2 memuat tepat lima studi dengan kolom Studi, Dataset, Metode, Metrik, Domain.
10 pertanyaan validasi mewakili skenario; ID dan seed tercatat.
EM, Hit@1, Accuracy (LLM-as-judge) dihitung untuk kedua konfigurasi (Tabel 1).
Token tanpa RAG dan dengan RAG dihitung per pertanyaan (Tabel 2) beserta biaya indexing.
Setiap sitasi pada Bab 1–3 memiliki comment berisi lokasi dan kutipan pendukung.
Tautan GitHub aktif dan README lengkap.
Tautan video Zoom dapat dibuka, wajah tampil sepanjang video.
Lampiran B. Templat Halaman Sampul
Isian	Contoh / format
Judul proyek	[judul spesifik, mis. GraphRAG untuk Multi-hop QA pada HotpotQA]
Nama dan NIM	[nama lengkap — NRP]
Tautan GitHub	https://github.com/<username>/<nama-repositori>;
Hash commit final	[7 karakter pertama commit terakhir]
Tautan video demo Zoom	unlisted youtube
Dataset dan model	[nama dataset, LLM generator, LLM judge]
 

Lampiran C. Contoh Prompt LLM-as-Judge
Anda adalah penilai. Nilai apakah JAWABAN MODEL setara maknanya dengan salah satu JAWABAN EMAS untuk PERTANYAAN.
Aturan: sinonim, singkatan, dan perbedaan format penulisan dianggap benar; jawaban yang kurang, salah, atau menambah fakta yang bertentangan dianggap salah. Jangan menilai gaya bahasa.
Keluaran hanya JSON: {"verdict": "benar" | "salah", "reason": "satu kalimat"}
PERTANYAAN: {question}
JAWABAN EMAS: {gold_answers}
JAWABAN MODEL: {model_answer}
Daftar Pustaka (Rujukan Tugas, Format IEEE)
Rujukan berikut dipakai pada tugas ini dan boleh dijadikan titik awal. Mahasiswa wajib membaca makalah aslinya.

D. Edge et al., "From local to global: A graph RAG approach to query-focused summarization," arXiv:2404.16130, 2024.
P. Lewis et al., "Retrieval-augmented generation for knowledge-intensive NLP tasks," in Adv. Neural Inf. Process. Syst. (NeurIPS), vol. 33, 2020.
W.-t. Yih, M. Richardson, C. Meek, M.-W. Chang, and J. Suh, "The value of semantic parse labeling for knowledge base question answering," in Proc. 54th Annu. Meeting Assoc. Comput. Linguist. (ACL), 2016, pp. 201–206.
A. Talmor and J. Berant, "The web as a knowledge-base for answering complex questions," in Proc. NAACL-HLT, 2018, pp. 641–651.
Z. Yang et al., "HotpotQA: A dataset for diverse, explainable multi-hop question answering," in Proc. Conf. Empirical Methods Natural Lang. Process. (EMNLP), 2018, pp. 2369–2380.
S. Wu et al., "STaRK: Benchmarking LLM retrieval on textual and relational knowledge bases," in Adv. Neural Inf. Process. Syst. (NeurIPS) Datasets and Benchmarks Track, 2024, arXiv:2404.13207.
X. He et al., "G-Retriever: Retrieval-augmented generation for textual graph understanding and question answering," in Adv. Neural Inf. Process. Syst. (NeurIPS), 2024, arXiv:2402.07630.
B. Peng et al., "Graph retrieval-augmented generation: A survey," arXiv:2408.08921, 2024.
P. Rajpurkar, J. Zhang, K. Lopyrev, and P. Liang, "SQuAD: 100,000+ questions for machine comprehension of text," in Proc. Conf. Empirical Methods Natural Lang. Process. (EMNLP), 2016, pp. 2383–2392.
L. Zheng et al., "Judging LLM-as-a-judge with MT-Bench and Chatbot Arena," in Adv. Neural Inf. Process. Syst. (NeurIPS) Datasets and Benchmarks Track, 2023, arXiv:2306.05685.
S. Es, J. James, L. Espinosa-Anke, and S. Schockaert, "RAGAs: Automated evaluation of retrieval augmented generation," in Proc. EACL System Demonstrations, 2024, arXiv:2309.15217.