// Shared synthetic XML generator, used only by test tooling.
const esc = (value) => String(value).replace(/[&<>"']/g, (character) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" })[character]);
export function fixtureXml(target, district, month) {
    const rows = Array.from({ length: 1000 }, (_, i) => {
      const matched = i < 10;
      return `<item><umdNm>${matched ? esc(target.legalDong.replace(/\s+/g, "")) : "fixture-unmatched"}</umdNm><jibun>${matched ? esc(target.lotNumber) : "999999"}</jibun><aptNm>Fixture-${i}</aptNm><aptSeq>${district}-${i}</aptSeq><excluUseAr>39.50</excluUseAr><dealYear>${month.slice(0,4)}</dealYear><dealMonth>${month.slice(4)}</dealMonth><dealDay>10</dealDay><deposit>${10000+i}</deposit><monthlyRent>50</monthlyRent><floor>5</floor><contractType>신규</contractType></item>`;
    }).join("");
    const body = Buffer.from(`<?xml version="1.0" encoding="UTF-8"?><response><header><resultCode>000</resultCode></header><body><items>${rows}</items><numOfRows>1000</numOfRows><pageNo>1</pageNo><totalCount>1000</totalCount></body></response>`, "utf8");
    return body;
}
